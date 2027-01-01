# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Exercise sequential conversational revisions in the rendered Studio UI.

This runner uses one browser page and one project for the initial request and
all subsequent edits. It records the SSE result, saved project revision count,
node preservation, browser errors, and latency for each conversational turn.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import secrets
import socket
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT))


def _decode_sse(body: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for frame in body.replace("\r\n", "\n").split("\n\n"):
        kind = "message"
        data_lines: List[str] = []
        for line in frame.splitlines():
            if line.startswith("event:"):
                kind = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            try:
                events.append({"event": kind, "data": json.loads("\n".join(data_lines))})
            except json.JSONDecodeError:
                continue
    return events


def _revision_prompts(count: int) -> List[str]:
    prompts = [
        "Create a workflow with a manual trigger, a Processing node named Rainfall Summary that builds an illustrative 12-month rainfall series and calculates annual total and monthly mean, and an Output dashboard with a line chart and KPI cards. Label the sample data as illustrative.",
    ]
    for index in range(1, count + 1):
        label = f"Revision {index:02d}"
        prompts.append(
            f"Add one Processing node named '{label}' after Rainfall Summary. Configure it to calculate and expose revision_{index:02d} = {index}. Keep all existing nodes and connections."
        )
    return prompts


def _gateway_request(url: str, method: str, payload: Dict[str, Any], api_key: str, bearer: str = ""):
    headers = {"Accept": "application/json", "apikey": api_key, "Content-Type": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as response:
            raw = response.read()
            return response.status, json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        return exc.code, {}


@contextmanager
def _gateway_validation_session(isolated_root: str):
    """Create a disposable Supabase user and local encrypted gateway session."""
    from core import secrets_vault

    base = (secrets_vault.get_secret("SUPABASE_URL") or "").rstrip("/")
    public_key = secrets_vault.get_secret("SUPABASE_PUBLISHABLE_KEY") or secrets_vault.get_secret("SUPABASE_ANON_KEY") or ""
    service_key = secrets_vault.get_secret("SUPABASE_SERVICE_ROLE_KEY") or secrets_vault.get_secret("SUPABASE_SECRET_KEY") or ""
    if not all((base, public_key, service_key)):
        raise RuntimeError("Gateway browser validation requires configured Supabase credentials in the encrypted vault")

    env_names = (
        "AUTH_MODE", "SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_SERVICE_ROLE_KEY",
        "CALDREXA_AUTH_BROKER_SESSION_SECRET", "CALDREXA_PROJECTS_DIR",
    )
    old_env = {name: os.environ.get(name) for name in env_names}
    old_paths = {name: getattr(secrets_vault, name) for name in ("DATA_DIR", "VAULT_FILE", "KEY_FILE")}
    data_dir = os.path.join(isolated_root, "gateway-data")
    os.makedirs(data_dir, exist_ok=True)
    secrets_vault.DATA_DIR = data_dir
    secrets_vault.VAULT_FILE = os.path.join(data_dir, "secrets.vault.json")
    secrets_vault.KEY_FILE = os.path.join(data_dir, ".vault.key")
    email = f"caldrexa-studio-revisions-{uuid.uuid4().hex}@example.invalid"
    password = secrets.token_urlsafe(24)
    user_id = ""
    os.environ.update({
        "AUTH_MODE": "supabase",
        "SUPABASE_URL": base,
        "SUPABASE_ANON_KEY": public_key,
        "SUPABASE_SERVICE_ROLE_KEY": service_key,
        "CALDREXA_AUTH_BROKER_SESSION_SECRET": secrets.token_urlsafe(32),
        "CALDREXA_PROJECTS_DIR": os.path.join(isolated_root, "projects"),
    })
    try:
        status, created = _gateway_request(
            f"{base}/auth/v1/admin/users", "POST",
            {"email": email, "password": password, "email_confirm": True}, service_key, service_key,
        )
        if status not in (200, 201):
            raise RuntimeError(f"Supabase did not create the temporary browser-test user (HTTP {status})")
        user_id = str(created.get("id") or "")
        status, tokens = _gateway_request(
            f"{base}/auth/v1/token?grant_type=password", "POST",
            {"email": email, "password": password}, public_key,
        )
        access = str(tokens.get("access_token") or "")
        refresh = str(tokens.get("refresh_token") or "")
        if status != 200 or not user_id or not access or not refresh:
            raise RuntimeError(f"Supabase did not issue a temporary browser-test session (HTTP {status})")

        user_key = hashlib.sha256(email.encode("utf-8")).hexdigest()[:24].upper()
        secrets_vault.set_secret(f"CALDREXA_SB_ACCESS_{user_key}", access)
        secrets_vault.set_secret(f"CALDREXA_SB_REFRESH_{user_key}", refresh)
        from backend.server import _desktop_sign_user
        cookie = _desktop_sign_user({"email": email, "name": "Studio Revision Validation", "exp": 2_000_000_000})
        yield cookie
    finally:
        try:
            if user_id:
                usage_url = f"{base}/rest/v1/caldrexa_gateway_usage?scope=eq.user&owner_id=eq.{urllib.parse.quote(user_id)}"
                _gateway_request(usage_url, "DELETE", {}, service_key, service_key)
                _gateway_request(
                    f"{base}/auth/v1/admin/users/{urllib.parse.quote(user_id)}", "DELETE", {}, service_key, service_key,
                )
        finally:
            for name, value in old_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            for name, value in old_paths.items():
                setattr(secrets_vault, name, value)


async def _run(revisions: int, timeout_seconds: int, output: Path, gateway: bool = False) -> int:
    import uvicorn
    from playwright.async_api import async_playwright

    prompts = _revision_prompts(revisions)
    # The Studio deliberately routes an unassigned workspace to its default
    # project identity. Each campaign gets a fresh projects directory, so this
    # stable route remains isolated without relying on a path the app ignores.
    project_id = "001"
    records: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="caldrexa_studio_revisions_") as project_root:
        os.environ["CALDREXA_PROJECTS_DIR"] = project_root
        session_context = _gateway_validation_session(project_root) if gateway else None
        if session_context:
            cookie_context = session_context
            gateway_cookie = cookie_context.__enter__()
        else:
            gateway_cookie = ""
        try:
            from backend.server import app
        except Exception:
            if session_context:
                session_context.__exit__(*__import__("sys").exc_info())
            raise

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()
        base_url = f"http://127.0.0.1:{port}"
        ready = False
        for _ in range(100):
            try:
                import urllib.request
                with urllib.request.urlopen(base_url + "/api/health", timeout=1.5) as response:
                    ready = response.status == 200
                if ready:
                    break
            except Exception:
                await asyncio.sleep(0.2)
        if not ready:
            server.should_exit = True
            server_thread.join(timeout=5)
            if session_context:
                session_context.__exit__(None, None, None)
            raise RuntimeError("Local Studio server did not become healthy")

        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                if gateway_cookie:
                    await page.context.add_cookies([{
                        "name": "caldrexa_user", "value": gateway_cookie,
                        "url": base_url, "httpOnly": True, "sameSite": "Lax",
                    }])
                page_errors: List[str] = []
                failed_requests: List[str] = []
                page.on("pageerror", lambda error: page_errors.append(str(error)[:300]))
                page.on("requestfailed", lambda request: failed_requests.append(request.url.split("?", 1)[0]))
                await page.add_init_script("try { localStorage.setItem('caldrexa_onboarded_v1','1') } catch (_) {}")
                await page.goto(f"{base_url}/{project_id}", wait_until="domcontentloaded", timeout=30000)
                await page.evaluate("""() => {
                  for (const id of ['studioAuthGate','caldrexaIntroSplash','clxTourOverlay'])
                    document.getElementById(id)?.classList.add('hidden');
                  if (typeof chatMode !== 'undefined') chatMode = 'auto';
                }""")
                await page.wait_for_function(
                    "() => typeof coreNodesCatalog !== 'undefined' && Array.isArray(coreNodesCatalog) && coreNodesCatalog.length === 6",
                    timeout=15000,
                )

                baseline_ids: set[str] = set()
                last_revision_count = 0
                for index, prompt in enumerate(prompts):
                    record: Dict[str, Any] = {"turn": index, "prompt": prompt}
                    started = time.monotonic()
                    try:
                        async with page.expect_response(
                            lambda response: "/api/chat/message/stream" in response.url,
                            timeout=timeout_seconds * 1000,
                        ) as response_info:
                            await page.locator("#aiPromptInput").fill(prompt)
                            await page.locator("#aiPromptInput").press("Enter")
                        response = await response_info.value
                        body = await asyncio.wait_for(response.text(), timeout=timeout_seconds + 30)
                        events = _decode_sse(body)
                        result_event = next((event for event in reversed(events) if event["event"] == "result"), None)
                        error_event = next((event for event in reversed(events) if event["event"] == "error"), None)
                        result = result_event["data"] if result_event else {}
                        active_project_id = str(
                            result.get("project_id")
                            or await page.evaluate("() => currentProjectId")
                            or project_id
                        )
                        await page.wait_for_function(
                            "pid => String(currentProjectId) === String(pid)",
                            arg=active_project_id,
                            timeout=10000,
                        )
                        state = await page.evaluate(
                            """async (pid) => {
                              const [flowResponse, revisionsResponse] = await Promise.all([
                                fetch(`/api/projects/${encodeURIComponent(pid)}/flow`, {cache:'no-store'}),
                                fetch(`/api/projects/${encodeURIComponent(pid)}/revisions`, {cache:'no-store'})
                              ]);
                              return {
                                project_id: currentProjectId,
                                flow_status: flowResponse.status,
                                revisions_status: revisionsResponse.status,
                                flow: flowResponse.ok ? await flowResponse.json() : null,
                                revisions: revisionsResponse.ok ? await revisionsResponse.json() : null
                              };
                            }""",
                            active_project_id,
                        )
                        project_data = state.get("flow") or {}
                        flow = project_data.get("flow") if isinstance(project_data.get("flow"), dict) else project_data
                        nodes = flow.get("nodes") if isinstance(flow.get("nodes"), list) else []
                        node_ids = {str(node.get("id")) for node in nodes if isinstance(node, dict) and node.get("id")}
                        revision_rows = (state.get("revisions") or {}).get("revisions") or []
                        revision_count = len(revision_rows)
                        if index == 0:
                            baseline_ids = node_ids
                        preserved = sorted(baseline_ids & node_ids)
                        revision_advanced = revision_count > last_revision_count
                        baseline_preserved = baseline_ids.issubset(node_ids) if baseline_ids else bool(node_ids)
                        result_ok = bool(result_event) and str(result.get("status") or "").lower() not in {"failed", "blocked", "error"}
                        record.update({
                            "http_status": response.status,
                            "event_types": [event["event"] for event in events],
                            "action": result.get("action"),
                            "result_status": result.get("status"),
                            "reply_excerpt": str(result.get("reply") or "")[:500],
                            "reply_present": bool(result.get("reply")),
                            "error": error_event["data"] if error_event else None,
                            "project_id": state.get("project_id"),
                            "flow_status": state.get("flow_status"),
                            "revision_count": revision_count,
                            "revision_advanced": revision_advanced,
                            "node_count": len(nodes),
                            "preserved_baseline_node_ids": preserved,
                            "baseline_nodes_preserved": baseline_preserved,
                            "result_ok": result_ok,
                            "ok": (
                                response.status == 200
                                and result_ok
                                and state.get("project_id") == active_project_id
                                and state.get("flow_status") == 200
                                and baseline_preserved
                                and (index == 0 or revision_advanced)
                            ),
                        })
                        last_revision_count = revision_count
                    except Exception as exc:
                        record.update({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]})
                    record["latency_s"] = round(time.monotonic() - started, 3)
                    records.append(record)
                    payload = {
                        "started_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                        "surface": "Playwright Chromium / Caldrexa Studio unified autonomous chat",
                        "project_id": project_id,
                        "requested_revisions": revisions,
                        "completed_turns": len(records),
                        "passed_turns": sum(bool(row.get("ok")) for row in records),
                        "revision_advances": sum(bool(row.get("revision_advanced")) for row in records),
                        "baseline_preservation_failures": sum(not row.get("baseline_nodes_preserved", True) for row in records),
                        "campaign_status": "running",
                        "page_errors": page_errors,
                        "failed_requests": failed_requests,
                        "results": records,
                    }
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                    print(
                        f"Studio revision turn {index}/{revisions}: ok={record['ok']} "
                        f"revisions={record.get('revision_count')} nodes={record.get('node_count')} "
                        f"latency={record['latency_s']}s",
                        flush=True,
                    )
                await browser.close()
        finally:
            server.should_exit = True
            server_thread.join(timeout=10)
            if session_context:
                session_context.__exit__(None, None, None)

    payload["campaign_status"] = "completed" if len(records) == len(prompts) else "interrupted"
    payload["final_revision_count"] = records[-1].get("revision_count", 0) if records else 0
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(row.get("ok") for row in records) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revisions", type=int, default=20)
    parser.add_argument("--timeout-seconds", type=int, default=600)
    parser.add_argument("--output", type=Path, default=ROOT / "docs/validation_artifacts/studio_browser_sequential_revisions.json")
    parser.add_argument("--gateway", action="store_true", help="Use a disposable Supabase user and the authenticated openrouter/free gateway")
    args = parser.parse_args()
    if not 1 <= args.revisions <= 40:
        parser.error("--revisions must be between 1 and 40")
    if not 30 <= args.timeout_seconds <= 1800:
        parser.error("--timeout-seconds must be between 30 and 1800")
    return asyncio.run(_run(args.revisions, args.timeout_seconds, args.output.resolve(), args.gateway))


if __name__ == "__main__":
    raise SystemExit(main())
