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
import json
import os
import socket
import tempfile
import threading
import time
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
            f"Modify the existing project in place. Add one Processing node named '{label}' after the current final Processing node. Preserve every existing node, edge, input, and dashboard component. The new node should add a result field named revision_{index:02d} containing the revision number {index}. Do not rebuild the workflow."
        )
    return prompts


async def _run(revisions: int, timeout_seconds: int, output: Path) -> int:
    import uvicorn
    from playwright.async_api import async_playwright

    prompts = _revision_prompts(revisions)
    project_id = f"studio_revision_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}"
    records: List[Dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="caldrexa_studio_revisions_") as project_root:
        os.environ["CALDREXA_PROJECTS_DIR"] = project_root
        from backend.server import app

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
            raise RuntimeError("Local Studio server did not become healthy")

        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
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
                            project_id,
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
                                and state.get("project_id") == project_id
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

    payload["campaign_status"] = "completed" if len(records) == len(prompts) else "interrupted"
    payload["final_revision_count"] = records[-1].get("revision_count", 0) if records else 0
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if all(row.get("ok") for row in records) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revisions", type=int, default=20)
    parser.add_argument("--timeout-seconds", type=int, default=600)
    parser.add_argument("--output", type=Path, default=ROOT / "docs/validation_artifacts/studio_browser_sequential_revisions.json")
    args = parser.parse_args()
    if not 1 <= args.revisions <= 40:
        parser.error("--revisions must be between 1 and 40")
    if not 30 <= args.timeout_seconds <= 1800:
        parser.error("--timeout-seconds must be between 30 and 1800")
    return asyncio.run(_run(args.revisions, args.timeout_seconds, args.output.resolve()))


if __name__ == "__main__":
    raise SystemExit(main())
