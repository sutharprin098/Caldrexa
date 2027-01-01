# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Run curated prompts through the rendered Studio chat and save bounded evidence."""
from __future__ import annotations

import atexit
import argparse
import asyncio
import json
import os
import socket
import tempfile
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(ROOT))
ARTIFACT = ROOT / "docs" / "validation_artifacts" / "studio_browser_100_prompts.json"


def _decode_sse(body: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for frame in body.replace("\r\n", "\n").split("\n\n"):
        event_name = "message"
        data_lines = []
        for line in frame.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            try:
                data = json.loads("\n".join(data_lines))
            except json.JSONDecodeError:
                continue
            events.append({"event": event_name, "data": data})
    return events


def _write_artifact(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(8):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if attempt == 7:
                # Keep the fully-written uniquely named temp file for recovery.
                raise
            time.sleep(min(0.05 * (2 ** attempt), 0.5))


def _prompt_evidence_complete(item: Dict[str, Any]) -> bool:
    """Only skip successful prompts whose current-schema persistence evidence is present."""
    if not isinstance(item, dict) or not item.get("ok") or "persistence_ok" not in item:
        return False
    if not item.get("persistence_ok"):
        return False
    if item.get("action") == "synthesize_flow":
        try:
            persisted_node_count = int(item.get("persisted_node_count") or 0)
        except (TypeError, ValueError):
            return False
        return bool(item.get("persisted_project_id")) and item.get("flow_status") == 200 and persisted_node_count > 0
    return True


async def _run_campaign(limit: int, concurrency: int, timeout_ms: int, output_path: Path, resume: bool = False, gateway: bool = False) -> int:
    import uvicorn
    from playwright.async_api import async_playwright

    with tempfile.TemporaryDirectory(prefix="caldrexa_studio_100_") as project_root:
        os.environ["CALDREXA_PROJECTS_DIR"] = project_root
        session_context = None
        gateway_cookie = ""
        if gateway:
            from scripts.validate_studio_conversation_revisions import _gateway_validation_session
            session_context = _gateway_validation_session(project_root)
            gateway_cookie = session_context.__enter__()
            atexit.register(session_context.__exit__, None, None, None)
        from backend.server import app
        from scripts.production_validation_suite import UNSEEN_100_PROMPTS

        prompts = UNSEEN_100_PROMPTS[: max(0, min(limit, len(UNSEEN_100_PROMPTS)))]
        previous: Dict[str, Any] = {}
        if resume and output_path.exists():
            try:
                previous = json.loads(output_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"Cannot resume from invalid artifact {output_path}: {exc}") from exc
            if int(previous.get("prompt_count") or 0) != len(prompts):
                raise RuntimeError("Resume artifact prompt_count does not match the selected prompt campaign.")
        previous_results = previous.get("results") if isinstance(previous.get("results"), list) else []
        by_index = {int(item["idx"]): item for item in previous_results if isinstance(item, dict) and item.get("idx") is not None}
        results: List[Dict[str, Any]] = list(by_index.values())
        pending_prompts = [
            (index, prompt)
            for index, prompt in enumerate(prompts, 1)
            if not _prompt_evidence_complete(by_index.get(index) or {})
        ]
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        server_thread = threading.Thread(target=server.run, daemon=True)
        server_thread.start()
        base_url = f"http://127.0.0.1:{port}"
        ready = False
        for _ in range(100):
            try:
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

        started = time.monotonic()
        started_at_utc = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        original_started_at = previous.get("started_at_utc") or started_at_utc
        prior_interruption = previous.get("interruption_reason")
        # A live free-tier/local model shares CPU and request capacity with the
        # desktop app. Run this campaign serially by default; callers may still
        # opt into a small amount of concurrency for controlled environments.
        semaphore = asyncio.Semaphore(max(1, min(concurrency, 6)))
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)

            async def run_prompt(index: int, prompt: str) -> Dict[str, Any]:
                async with semaphore:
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
                    started_at = time.monotonic()
                    record: Dict[str, Any] = {"idx": index, "prompt": prompt}
                    try:
                        print(f"Studio prompt {index}/{len(prompts)}: submitted", flush=True)
                        await page.add_init_script("try { localStorage.setItem('caldrexa_onboarded_v1','1') } catch (_) {}")
                        await page.goto(
                            f"{base_url}/studio_prompt_{index:03d}",
                            wait_until="domcontentloaded",
                            timeout=timeout_ms,
                        )
                        await page.evaluate("""() => {
                          for (const id of ['studioAuthGate','caldrexaIntroSplash','clxTourOverlay'])
                            document.getElementById(id)?.classList.add('hidden');
                          if (typeof chatMode !== 'undefined') chatMode = 'auto';
                        }""")
                        async with page.expect_response(
                            lambda response: "/api/chat/message/stream" in response.url,
                            timeout=timeout_ms,
                        ) as response_info:
                            await page.locator("#aiPromptInput").fill(prompt)
                            await page.locator("#aiPromptInput").press("Enter")
                        response = await response_info.value
                        print(f"Studio prompt {index}/{len(prompts)}: stream headers {response.status}", flush=True)
                        response_text = await asyncio.wait_for(response.text(), timeout=max(30, timeout_ms / 1000))
                        events = _decode_sse(response_text)
                        result_event = next((event for event in reversed(events) if event["event"] == "result"), None)
                        error_event = next((event for event in reversed(events) if event["event"] == "error"), None)
                        result = result_event["data"] if result_event else {}
                        result_status = str(result.get("status") or "").lower()
                        result_ok = bool(result_event) and result_status not in {
                            "failed", "blocked", "error", "needs_config", "unauthorized",
                        } and bool(result.get("reply"))
                        project_id = str(result.get("project_id") or "")
                        flow_status = None
                        persisted_nodes = 0
                        if result_ok and result.get("action") == "synthesize_flow":
                            if not project_id:
                                project_id = await page.evaluate("() => currentProjectId")
                            flow_state = await page.evaluate(
                                """async (pid) => {
                                  const response = await fetch(`/api/projects/${encodeURIComponent(pid)}/flow`, {cache:'no-store'});
                                  return {status: response.status, payload: response.ok ? await response.json() : null};
                                }""",
                                project_id,
                            )
                            flow_status = flow_state.get("status")
                            payload = flow_state.get("payload") or {}
                            flow = payload.get("flow") if isinstance(payload.get("flow"), dict) else payload
                            persisted_nodes = len(flow.get("nodes") or [])
                        persistence_ok = result.get("action") != "synthesize_flow" or (
                            flow_status == 200 and persisted_nodes > 0
                        )
                        record.update({
                            "http_status": response.status,
                            "event_types": [event["event"] for event in events],
                            "action": result.get("action"),
                            "status": result.get("status"),
                            "result_ok": result_ok,
                            "reply_present": bool(result.get("reply")),
                            "flow_node_count": len((result.get("flow") or {}).get("nodes") or []),
                            "persisted_project_id": project_id or None,
                            "flow_status": flow_status,
                            "persisted_node_count": persisted_nodes,
                            "persistence_ok": persistence_ok,
                            "error": error_event["data"] if error_event else None,
                            "ok": response.status == 200 and result_ok and persistence_ok and error_event is None,
                        })
                    except Exception as error:
                        record.update({"ok": False, "error": f"{type(error).__name__}: {error}"[:500]})
                    record["latency_s"] = round(time.monotonic() - started_at, 3)
                    record["page_errors"] = page_errors
                    record["failed_requests"] = failed_requests
                    await page.close()
                    return record

            payload = {
                "started_at_utc": original_started_at,
                "surface": "Playwright Chromium / Caldrexa Studio unified chat",
                "prompt_count": len(prompts),
                "completed": len(results),
                "passed": sum(bool(item.get("ok")) for item in results),
                "campaign_status": "running",
                "resumed_at_utc": started_at_utc if resume else None,
                "prior_interruption": prior_interruption,
                "elapsed_s": round(time.monotonic() - started, 3),
                "results": results,
            }
            _write_artifact(output_path, payload)
            tasks = [asyncio.create_task(run_prompt(i, prompt)) for i, prompt in pending_prompts]
            quota_blocked = False
            for task in asyncio.as_completed(tasks):
                record = await task
                old = by_index.get(record["idx"])
                if old:
                    attempts = list(old.get("attempt_history") or [])
                    attempts.append({key: value for key, value in old.items() if key != "attempt_history"})
                    record["attempt_history"] = attempts
                by_index[record["idx"]] = record
                results = list(by_index.values())
                results.sort(key=lambda item: item["idx"])
                payload = {
                    "started_at_utc": original_started_at,
                    "surface": "Playwright Chromium / Caldrexa Studio unified chat",
                    "prompt_count": len(prompts),
                    "completed": len(results),
                    "passed": sum(bool(item.get("ok")) for item in results),
                    "campaign_status": "running",
                    "resumed_at_utc": started_at_utc if resume else None,
                    "prior_interruption": prior_interruption,
                    "elapsed_s": round(time.monotonic() - started, 3),
                    "results": results,
                }
                _write_artifact(output_path, payload)
                print(f"Studio prompt {record['idx']}/{len(prompts)}: ok={record['ok']} action={record.get('action')} latency={record['latency_s']}s", flush=True)
                if gateway and int((record.get("error") or {}).get("status_code") or 0) == 429:
                    quota_blocked = True
                    for pending in tasks:
                        if not pending.done():
                            pending.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    break
            await browser.close()
        server.should_exit = True
        server_thread.join(timeout=10)
        passed = sum(bool(item.get("ok")) for item in results)
        payload.update({
            "completed": len(results),
            "passed": passed,
            "campaign_status": "interrupted_quota" if quota_blocked else "complete" if len(results) == len(prompts) and passed == len(prompts) else "completed_with_failures",
            "elapsed_s": round(time.monotonic() - started, 3),
            "results": sorted(results, key=lambda item: item["idx"]),
        })
        if quota_blocked:
            payload["interrupted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
            payload["interruption_reason"] = "The authenticated free-only gateway returned HTTP 429 quota/rate-limit response; remaining prompts were not submitted."
        _write_artifact(output_path, payload)
        print(f"Studio browser campaign complete: {passed}/{len(prompts)} responses; artifact={output_path}", flush=True)
        if session_context:
            atexit.unregister(session_context.__exit__)
            session_context.__exit__(None, None, None)
        return 0 if passed == len(prompts) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=100, help="Number of curated prompts to send through Studio")
    parser.add_argument("--concurrency", type=int, default=3, help="Concurrent independent Studio browser sessions (max 6)")
    parser.add_argument("--timeout-seconds", type=float, default=600, help="Maximum time to wait for one Studio response")
    parser.add_argument("--output", type=Path, default=ARTIFACT)
    parser.add_argument("--resume", action="store_true", help="Skip successful prompts and retry missing or failed prompts in an existing artifact")
    parser.add_argument("--gateway", action="store_true", help="Use a disposable Supabase user and authenticated free-only OpenRouter gateway")
    args = parser.parse_args()
    try:
        return asyncio.run(_run_campaign(args.limit, args.concurrency, max(1000, int(args.timeout_seconds * 1000)), args.output, resume=args.resume, gateway=args.gateway))
    except KeyboardInterrupt:
        if args.output.exists():
            try:
                data = json.loads(args.output.read_text(encoding="utf-8"))
                data["campaign_status"] = "interrupted"
                data["interrupted_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                data["interruption_reason"] = "The campaign process received KeyboardInterrupt. Completed prompt evidence is preserved."
                _write_artifact(args.output, data)
            except (OSError, json.JSONDecodeError):
                pass
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
