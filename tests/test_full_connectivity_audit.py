# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Post-refactoring full-stack connectivity, runtime verification, resource-budget, and browser E2E audit tests."""
from __future__ import annotations

import io
import json
import os
import re
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import rasterio
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from rasterio.transform import from_origin

from backend import server as backend_server
from core.agent_tools import AgentToolRegistry
from core.ai_workflow_planner import build_execution_plan
from core.browser_verifier import BrowserDashboardVerifier
from core.data_lake import ResourceBudgetExceeded
from core.geoai.cog_io import AOIReader
from core.nodes.base import ExecutionContext, NodeRegistry
from core.nodes.pipeline_nodes import DataSourceNode
from core.queue.job_store import JobStore
from core.queue.worker import CaldrexaWorker
from web_portal import app as portal_module

REPO_ROOT = Path(__file__).resolve().parents[1]


def _extract_api_paths_from_html(html_files: list[Path], *, exclude_files: set[str] | None = None) -> set[str]:
    # Match first-party /api/... routes (relative or ${API_BASE}/api/... or ${window.location.origin}/api/...),
    # excluding external third-party URLs like https://discord.com/api/webhooks/...
    pat = re.compile(r"""(?<!https://discord\.com)(?<!http://discord\.com)(?:['"`>]|API_BASE\}|origin\}|caldrexa-host)(/api/[A-Za-z0-9_./${}()'-]+)""")
    found: set[str] = set()
    skip = exclude_files or set()
    for fp in html_files:
        if fp.name in skip:
            continue
        text = fp.read_text(encoding="utf-8", errors="ignore")
        for match in pat.finditer(text):
            raw = match.group(1).split("?")[0].split("'")[0].split('"')[0].split("`")[0].rstrip("/.,;)")
            norm = re.sub(r"\$\{[^}]+\}", "{param}", raw)
            norm = re.sub(r"\{[A-Za-z0-9_]+\}", "{param}", norm)
            if norm.startswith("/api/") and len(norm) > 5:
                found.add(norm)
    return found


def _route_regexes(fastapi_app) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    for route in fastapi_app.routes:
        if isinstance(route, APIRoute):
            p = route.path.rstrip("/") or "/"
            p = re.sub(r"\{[^/}:]+:path\}", r"__PATH_PARAM__", p)
            p = re.sub(r"\{[^/}]+\}", r"[^/]+", p)
            p = p.replace("__PATH_PARAM__", r".+")
            patterns.append(re.compile("^" + p + "$"))
    return patterns


class TestFullConnectivityAudit(unittest.TestCase):
    def test_all_studio_ui_endpoints_exist_in_backend(self):
        ui_files = sorted((REPO_ROOT / "ui").glob("*.html"))
        self.assertGreaterEqual(len(ui_files), 4)
        ui_apis = _extract_api_paths_from_html(ui_files)
        self.assertGreaterEqual(len(ui_apis), 40)
        compiled_routes = _route_regexes(backend_server.app)
        unmatched = []
        for api_path in sorted(ui_apis):
            probe_path = api_path.replace("{param}", "sample_id")
            if not any(rx.match(probe_path) for rx in compiled_routes):
                unmatched.append(api_path)
        self.assertEqual(unmatched, [], f"Studio UI references retired/missing backend routes: {unmatched}")

    def test_all_web_portal_endpoints_and_pages_resolve(self):
        portal_files = sorted((REPO_ROOT / "web_portal").glob("*.html"))
        self.assertGreaterEqual(len(portal_files), 15)
        # docs.html documents Studio API routes (verified against backend_server.app); all other portal HTML files call portal_module.app.
        portal_apis = _extract_api_paths_from_html(portal_files, exclude_files={"docs.html"})
        portal_routes = _route_regexes(portal_module.app)
        unmatched_portal = [
            p for p in sorted(portal_apis)
            if not any(rx.match(p.replace("{param}", "sample_id")) for rx in portal_routes)
        ]
        self.assertEqual(unmatched_portal, [], f"Web portal HTML references missing portal routes: {unmatched_portal}")

        docs_apis = _extract_api_paths_from_html([REPO_ROOT / "web_portal" / "docs.html"])
        studio_routes = _route_regexes(backend_server.app) + portal_routes
        unmatched_docs = [
            p for p in sorted(docs_apis)
            if not any(rx.match(p.replace("{param}", "sample_id")) for rx in studio_routes)
        ]
        self.assertEqual(unmatched_docs, [], f"web_portal/docs.html documents non-existent API routes: {unmatched_docs}")

        client = TestClient(portal_module.app)
        for page in (
            "/", "/about", "/pricing", "/docs", "/blog", "/contact",
            "/account", "/admin", "/download", "/auth", "/privacy",
            "/terms", "/cookies", "/refund", "/security", "/support", "/use-cases",
        ):
            resp = client.get(page, follow_redirects=False)
            self.assertIn(resp.status_code, {200, 302, 307}, f"Portal route {page} returned {resp.status_code}")

    def test_all_registered_nodes_in_catalog_and_planner_contracts(self):
        NodeRegistry.load_builtins()
        core_only = {n["node_type"] for n in NodeRegistry.get_catalog(include_extended=False)}
        self.assertEqual(
            core_only,
            {"trigger", "data", "storage", "processing", "logic", "output"},
        )

        client = TestClient(backend_server.app)
        resp = client.get("/api/nodes/catalog?include_extended=true")
        self.assertEqual(resp.status_code, 200)
        catalog_nodes = {n["node_type"]: n for n in resp.json()["nodes"]}
        expected_extended = {
            "trigger", "data", "storage", "processing", "logic", "output",
        }
        self.assertTrue(expected_extended.issubset(set(catalog_nodes.keys())), f"Missing nodes: {expected_extended - set(catalog_nodes.keys())}")

        for ntype in sorted(expected_extended):
            cls = NodeRegistry._nodes.get(ntype)
            self.assertIsNotNone(cls, f"Node '{ntype}' missing from NodeRegistry")
            inst = cls()
            schema = inst.to_schema()
            self.assertEqual(schema["node_type"], ntype)
            self.assertIsInstance(schema["inputs"], list)
            self.assertIsInstance(schema["outputs"], list)
            self.assertIsInstance(schema["config_schema"], list)

        plan = build_execution_plan(
            [
                {"id": "n1", "type": "trigger", "data": {"node_type": "trigger", "config": {}}},
                {"id": "n2", "type": "switch_router", "data": {"node_type": "switch_router", "config": {"field": "kind", "case_0": "dem"}}},
                {"id": "n3", "type": "merge", "data": {"node_type": "merge", "config": {"mode": "combine"}}},
            ],
            [
                {"source": "n1", "target": "n2"},
                {"source": "n2", "target": "n3", "sourceHandle": "case_0", "targetHandle": "input_a"},
            ],
        )
        self.assertNotEqual(plan.get("status"), "blocked")

    def test_every_execution_path_enforces_verigeo_and_log_redaction(self):
        client = TestClient(backend_server.app)

        # 1. /api/execute/test-step runs VeriGeoRuntimeMiddleware + redacts credentials in logs
        bad_code = (
            "def run(inputs, config, ctx):\n"
            "    ctx.log('Authorization: Bearer super_secret_token_999')\n"
            "    bad_fc = {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': {'malformed': True}}]}\n"
            "    return {'outputs': {'result': {'geojson': bad_fc}}}\n"
        )
        step_resp = client.post(
            "/api/execute/test-step",
            json={
                "node": {
                    "id": "py1",
                    "type": "python_process",
                    "data": {"node_type": "python_process", "config": {"code": bad_code}},
                },
                "input_data": {},
            },
        )
        self.assertEqual(step_resp.status_code, 200)
        step_body = step_resp.json()
        self.assertIn("verigeo_verification", step_body)
        self.assertFalse(step_body["verigeo_verification"]["ok"])
        self.assertEqual(step_body["status"], "failed")
        self.assertEqual(step_body["output"], {})
        joined_logs = "\n".join(step_body.get("logs") or [])
        self.assertNotIn("super_secret_token_999", joined_logs)
        self.assertIn("[REDACTED]", joined_logs)

        # 2. /api/execute/dynamic attaches VeriGeo verification and rejects invalid output by default.
        dyn_resp = client.post(
            "/api/execute/dynamic",
            json={
                "code": (
                    "def execute_node(inputs=None, user_files=None, config=None):\n"
                    "    return {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': {'malformed': True}}]}\n"
                ),
                "inputs": {},
                "config": {},
            },
        )
        self.assertEqual(dyn_resp.status_code, 200)
        dyn_body = dyn_resp.json()
        self.assertIn("verigeo_verification", dyn_body)
        self.assertFalse(dyn_body["verigeo_verification"]["ok"])
        self.assertEqual(dyn_body["status"], "error")
        self.assertNotIn("result", dyn_body)

        # 3. /api/gas/invoke connects cleanly via CaldrexaGasBridge.dispatch_to_agent
        gas_list = client.get("/api/gas/agents").json()
        self.assertGreater(gas_list["count"], 0)
        first_agent = gas_list["agents"][0]["id"]
        gas_inv = client.post(
            "/api/gas/invoke",
            json={"prompt": "Inspect CRS compatibility", "context": {"agent_id": first_agent}},
        )
        self.assertEqual(gas_inv.status_code, 200)
        self.assertEqual(gas_inv.json()["status"], "success")
        self.assertEqual(gas_inv.json()["result"]["status"], "success")

        # 4. Background worker queue enforces VeriGeoRuntimeMiddleware and JobStore error redaction
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(db_path=os.path.join(tmp, "jobs.db"))
            worker = CaldrexaWorker(store=store, worker_tags=["default"], work_dir=os.path.join(tmp, "work"))
            valid_code = (
                "def run(inputs, config, ctx):\n"
                "    fc = {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {'v': 1}, "
                "'geometry': {'type': 'Point', 'coordinates': [77.2, 28.6]}}]}\n"
                "    return {'outputs': {'result': {'geojson': fc}}}\n"
            )
            run_id = store.enqueue_pipeline(
                [{"id": "p1", "type": "python_process", "data": {"node_type": "python_process", "config": {"code": valid_code}}}],
                [],
                {"project_id": "verigeo_q"},
            )
            worker.run_once()
            run_state = store.get_run_status(run_id)
            self.assertEqual(run_state["status"], "completed")
            job_res = run_state["jobs"][0]["result"]
            self.assertTrue(job_res["verigeo_verification"]["ok"])
            self.assertTrue(job_res["verigeo_verification"]["structural_checks_only"])
            self.assertFalse(job_res["verigeo_verification"]["scientifically_verified"])

    def test_every_data_path_enforces_resource_budgets(self):
        with tempfile.TemporaryDirectory() as tmp:
            tif_path = os.path.join(tmp, "big_test.tif")
            arr = np.ones((200, 200), dtype=np.float32)
            with rasterio.open(
                tif_path,
                "w",
                driver="GTiff",
                height=200,
                width=200,
                count=1,
                dtype="float32",
                crs="EPSG:4326",
                transform=from_origin(77.0, 29.0, 0.005, 0.005),
            ) as dst:
                dst.write(arr, 1)

            reader = AOIReader(cache_dir=os.path.join(tmp, "cog_cache"))
            with patch.dict(os.environ, {"CALDREXA_MAX_PIXELS": "1000"}, clear=False):
                with self.assertRaises(ResourceBudgetExceeded):
                    reader.read_window(tif_path, (77.0, 28.0, 78.0, 29.0))
                # Explicit approval succeeds
                approved = reader.read_window(tif_path, (77.0, 28.0, 78.0, 29.0), budget_approved=True)
                self.assertEqual(approved.array.shape, (200, 200))

            # AgentToolRegistry._fetch_cog_window surfaces needs_approval without bypassing budget
            with patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp, "CALDREXA_MAX_PIXELS": "500"}, clear=False), \
                 patch("core.api_client.validate_url", return_value=None):
                reg = AgentToolRegistry(project_id="budget_proj")
                # A model-supplied flag is not explicit user approval and must
                # not bypass the configured pixel budget.
                res = reg.execute("fetch_cog_window", {
                    "href": tif_path,
                    "bbox": [77.0, 28.0, 78.0, 29.0],
                    "budget_approved": True,
                })
                self.assertFalse(res["ok"])
                self.assertTrue(res.get("needs_approval"))

                # Exercise the full agent -> opaque approval -> one-use API flow.
                client = TestClient(backend_server.app)
                with patch.object(backend_server.openrouter, "is_configured", return_value=True), \
                     patch.object(backend_server.openrouter, "chat_with_tools", side_effect=[{
                         "action": "tool_call",
                         "tool": "fetch_cog_window",
                         "args": {"href": tif_path, "bbox": [77.0, 28.0, 78.0, 29.0]},
                     }]), \
                     patch("core.geoai.cog_io.AOIReader", side_effect=lambda: AOIReader(cache_dir=os.path.join(tmp, "approved_cog_cache"))):
                    agent_response = client.post("/api/chat/message", json={
                        "message": "Read the requested COG window",
                        "project_id": "budget_proj",
                        "mode": "agent",
                    })
                    self.assertEqual(agent_response.status_code, 200, agent_response.text)
                    agent_body = agent_response.json()
                    self.assertEqual(agent_body["status"], "needs_approval")
                    self.assertNotIn(tif_path, json.dumps(agent_body))
                    approval_id = agent_body["pending_approval"]["approval_id"]

                    wrong_project = client.post("/api/agent/approve-budget", json={
                        "project_id": "other_project", "approval_id": approval_id,
                    })
                    self.assertEqual(wrong_project.status_code, 404)
                    approved_response = client.post("/api/agent/approve-budget", json={
                        "project_id": "budget_proj", "approval_id": approval_id,
                    })
                    self.assertEqual(approved_response.status_code, 200, approved_response.text)
                    self.assertEqual(approved_response.json()["result"]["shape"], [200, 200])
                    reused_response = client.post("/api/agent/approve-budget", json={
                        "project_id": "budget_proj", "approval_id": approval_id,
                    })
                    self.assertEqual(reused_response.status_code, 404)

            # DataSourceNode._http_json enforces CALDREXA_API_MAX_RESPONSE_BYTES
            ds_node = DataSourceNode()
            huge_bytes = b'{"data": "' + (b"x" * 4096) + b'"}'

            class _FakeResp(io.BytesIO):
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    self.close()

            with patch.dict(os.environ, {"CALDREXA_API_MAX_RESPONSE_BYTES": "1024"}, clear=False), \
                 patch("core.api_client.validate_url", return_value=None), \
                 patch("urllib.request.urlopen", return_value=_FakeResp(huge_bytes)):
                with self.assertRaises(ResourceBudgetExceeded):
                    ds_node._http_json("https://example.com/huge.json")

    def test_conversational_revisions_undo_redo_rollback_and_agent_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}, clear=False):
                client = TestClient(backend_server.app)
                pid = "rev_e2e"
                flow_v1 = {
                    "flow_title": "Initial Elevation Flow",
                    "nodes": [
                        {"id": "t1", "type": "trigger", "data": {"title": "Manual Start", "node_type": "trigger", "config": {"mode": "manual"}}},
                        {"id": "p1", "type": "python_process", "data": {"title": "Compute Stats", "node_type": "python_process", "config": {"code": "def run(inputs, config, ctx):\n    return {'outputs': {'result': {'v': 1}}}\n", "keep_param": 42}}},
                    ],
                    "edges": [{"id": "e1", "source": "t1", "target": "p1"}],
                }
                r_save = client.post(f"/api/projects/{pid}/flow", json=flow_v1)
                self.assertEqual(r_save.status_code, 200)

                # Apply 2 surgical agent patches preserving unaffected node t1 and keep_param
                reg = AgentToolRegistry(project_id=pid)
                p_res1 = reg.execute(
                    "patch_workflow",
                    {
                        "summary": "Add dashboard node",
                        "patch": {
                            "add_nodes": [{"id": "d1", "type": "output_dashboard", "data": {"title": "Live Map", "node_type": "output_dashboard", "config": {"project_id": pid}}}],
                            "add_edges": [{"id": "e2", "source": "p1", "target": "d1"}],
                        },
                    },
                )
                self.assertTrue(p_res1["ok"])
                p_res2 = reg.execute(
                    "patch_workflow",
                    {
                        "summary": "Add alert node",
                        "patch": {
                            "add_nodes": [{"id": "a1", "type": "alert", "data": {"title": "Threshold Alert", "node_type": "alert", "config": {"project_id": pid, "condition": ">=", "threshold": 0.8}}}],
                            "add_edges": [{"id": "e3", "source": "p1", "target": "a1"}],
                        },
                    },
                )
                self.assertTrue(p_res2["ok"])

                revs = client.get(f"/api/projects/{pid}/revisions").json()
                self.assertEqual(len(revs["revisions"]), 3)
                self.assertTrue(revs["can_undo"])

                diff = client.get(f"/api/projects/{pid}/revisions/diff?from_rev=rev_0001&to_rev=rev_0003").json()
                self.assertEqual(diff["flow"]["added_nodes"], ["a1", "d1"])
                self.assertIn("t1", diff["flow"]["preserved_nodes"])

                # Undo twice -> restores exact 2-node baseline workflow
                u1 = client.post(f"/api/projects/{pid}/undo").json()
                self.assertEqual(u1["status"], "success")
                self.assertEqual(len(u1["flow"]["nodes"]), 3)
                u2 = client.post(f"/api/projects/{pid}/undo").json()
                self.assertEqual(u2["status"], "success")
                self.assertEqual(len(u2["flow"]["nodes"]), 2)

                # Redo once -> restores 3-node state with keep_param intact
                rd = client.post(f"/api/projects/{pid}/redo").json()
                self.assertEqual(rd["status"], "success")
                self.assertEqual(len(rd["flow"]["nodes"]), 3)
                p1_node = next(n for n in rd["flow"]["nodes"] if n["id"] == "p1")
                self.assertEqual(p1_node["data"]["config"]["keep_param"], 42)

                # Rollback to rev_0003 -> restores 4-node state as append-only rev_0004
                rb = client.post(f"/api/projects/{pid}/rollback/rev_0003").json()
                self.assertEqual(rb["status"], "success")
                self.assertEqual(len(rb["flow"]["nodes"]), 4)
                self.assertEqual(rb["head_rev_id"], "rev_0004")

                # Autonomous agent mode via /api/chat/message & /api/agent/run/stream SSE
                fake_decisions = [
                    {"action": "tool_call", "thought": "Inspect state", "tool": "inspect_project_state", "args": {}},
                    {"action": "final", "status": "completed", "reply": "Project has 4 verified nodes.", "summary": "Inspected state"},
                ]
                with patch.object(backend_server.openrouter, "is_configured", return_value=True), \
                     patch.object(backend_server.openrouter, "chat_with_tools", side_effect=fake_decisions):
                    chat_agent = client.post(
                        "/api/chat/message",
                        json={"message": "Inspect my current workflow", "project_id": pid, "mode": "agent"},
                    )
                    self.assertEqual(chat_agent.status_code, 200)
                    ca_body = chat_agent.json()
                    self.assertEqual(ca_body["action"], "agent_run")
                    self.assertEqual(len(ca_body["flow"]["nodes"]), 4)

                with patch("core.ai_router.AIRouterClient.is_configured", return_value=True), \
                     patch("core.ai_router.AIRouterClient.chat_with_tools", side_effect=list(fake_decisions)):
                    sse_resp = client.post(
                        "/api/agent/run/stream",
                        json={"prompt": "Inspect state via stream", "project_id": pid},
                    )
                    self.assertEqual(sse_resp.status_code, 200)
                    self.assertIn("event: step", sse_resp.text)
                    self.assertIn("event: result", sse_resp.text)

    def test_real_playwright_browser_studio_e2e(self):
        import uvicorn
        from playwright.sync_api import sync_playwright

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]

        with tempfile.TemporaryDirectory() as tmp:
            old_proj_dir = os.environ.get("CALDREXA_PROJECTS_DIR")
            os.environ["CALDREXA_PROJECTS_DIR"] = tmp
            config = uvicorn.Config(backend_server.app, host="127.0.0.1", port=port, log_level="warning")
            srv = uvicorn.Server(config)
            th = threading.Thread(target=srv.run, daemon=True)
            th.start()

            base_url = f"http://127.0.0.1:{port}"
            ready = False
            for _ in range(40):
                try:
                    import urllib.request
                    with urllib.request.urlopen(f"{base_url}/api/health", timeout=1.5) as r:
                        if r.status == 200:
                            ready = True
                            break
                except Exception:
                    time.sleep(0.2)
            self.assertTrue(ready, "Local Uvicorn server failed to start for Playwright E2E")

            page_errors: list[str] = []
            server_500s: list[str] = []
            test_step_posts: list[dict] = []
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    context = browser.new_context(viewport={"width": 1440, "height": 900})
                    context.add_init_script("try { localStorage.setItem('caldrexa_onboarded_v1', '1'); } catch (_) {}")
                    page = context.new_page()
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.on(
                        "response",
                        lambda resp: server_500s.append(f"{resp.status} {resp.url}") if resp.status >= 500 else None,
                    )
                    # This browser workflow exercises authenticated Studio UI
                    # behavior; desktop account and credential verification
                    # are covered by the dedicated API authentication tests.
                    page.route(
                        "**/api/account",
                        lambda route: route.fulfill(
                            status=200,
                            content_type="application/json",
                            body=json.dumps({
                                "signed_in": True,
                                "user": {"email": "browser-e2e@example.test", "name": "Browser E2E"},
                                "profile": {"email": "browser-e2e@example.test", "name": "Browser E2E", "plan": "free"},
                                "consent_logs": [],
                            }),
                        ) if route.request.method == "GET" else route.continue_(),
                    )

                    page.goto(f"{base_url}/e2e_browser_proj", wait_until="domcontentloaded", timeout=30000)
                    page.evaluate(
                        """() => {
                            if (typeof finishCaldrexaTour === 'function') finishCaldrexaTour();
                            for (const id of ['studioAuthGate', 'caldrexaIntroSplash', 'clxTourOverlay']) {
                                const el = document.getElementById(id);
                                if (el) el.classList.add('hidden');
                            }
                        }"""
                    )

                    # The Studio exposes the 6 universal core nodes; provider and
                    # algorithm variants are configured within those nodes.
                    page.wait_for_function("() => typeof coreNodesCatalog !== 'undefined' && Array.isArray(coreNodesCatalog) && coreNodesCatalog.length === 6", timeout=15000)
                    catalog_types = page.evaluate("() => coreNodesCatalog.map(n => n.node_type)")
                    self.assertTrue({"trigger", "data", "storage", "processing", "logic", "output"}.issubset(set(catalog_types)))

                    # Questions and workflow tasks share one unified autonomous chat.
                    self.assertEqual(page.evaluate("() => chatMode"), "auto")
                    self.assertEqual(page.locator("#btnModeAgent, #btnModeAsk, #btnModeAction").count(), 0)

                    # Render and use the resource-budget approval affordance in
                    # the actual Studio chat. The API handler is tested below
                    # with a real local raster and one-use token.
                    approval_id = "browser_budget_approval_token"
                    chat_result = {
                        "action": "agent_run",
                        "status": "needs_approval",
                        "project_id": "e2e_browser_proj",
                        "reply": "This COG read exceeds a configured resource budget.",
                        "steps_taken": 1,
                        "pending_approval": {
                            "approval_id": approval_id,
                            "budget_details": {"budget": "pixel_count", "requested_pixels": 90000000, "limit_pixels": 64000000},
                        },
                    }
                    page.route(
                        "**/api/chat/message/stream",
                        lambda route: route.fulfill(
                            status=200,
                            content_type="text/event-stream",
                            body=f"event: result\ndata: {json.dumps(chat_result)}\n\n",
                        ),
                    )
                    approval_posts = []
                    def _fake_approval(route):
                        approval_posts.append(json.loads(route.request.post_data or "{}"))
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({
                            "status": "completed",
                            "result": {"shape": [300, 300], "crs": "EPSG:32643"},
                        }))
                    page.route("**/api/agent/approve-budget", _fake_approval)
                    page.fill("#aiPromptInput", "Read a COG for this AOI")
                    page.locator("#aiPromptInput").press("Enter")
                    approval_button = page.get_by_role("button", name="Approve this exact read once")
                    approval_button.wait_for(timeout=10000)
                    self.assertIn("90,000,000", page.locator("#aiChatHistory").inner_text())
                    approval_button.click()
                    page.get_by_role("button", name="Approved read completed").wait_for(timeout=10000)
                    self.assertEqual(approval_posts, [{"approval_id": approval_id, "project_id": "e2e_browser_proj"}])

                    # Add Trigger -> Python Processing -> Output Dashboard via Studio UI functions
                    page.evaluate(
                        """async () => {
                            currentProjectId = 'e2e_browser_proj';
                            await addCatalogNodeToCanvas('trigger');
                        }"""
                    )
                    page.wait_for_timeout(250)
                    page.evaluate(
                        """async () => {
                            await addCatalogNodeToCanvas('processing');
                            edges.push({ id: 'e_1_2', source: nodes[0].id, target: nodes[1].id });
                            renderCanvasGraph();
                        }"""
                    )
                    custom_py = (
                        "def run(inputs, config, ctx):\n"
                        "    fc = {\n"
                        '        "type": "FeatureCollection",\n'
                        '        "features": [\n'
                        '            {"type": "Feature", "properties": {"station": "Alpha", "ndvi": 0.71}, "geometry": {"type": "Point", "coordinates": [77.21, 28.61]}},\n'
                        '            {"type": "Feature", "properties": {"station": "Beta", "ndvi": 0.63}, "geometry": {"type": "Point", "coordinates": [77.25, 28.64]}}\n'
                        "        ]\n"
                        "    }\n"
                        "    return {\n"
                        '        "outputs": {"result": {"geojson": fc, "metrics": {"mean_ndvi": 0.67, "station_count": 2}}},\n'
                        '        "metrics": {"mean_ndvi": 0.67, "station_count": 2},\n'
                        '        "summary": "Computed 2 verified NDVI station points"\n'
                        "    }\n"
                    )
                    self.assertEqual(page.get_by_role("button", name="AI Write Code").count(), 1)
                    self.assertEqual(page.locator('#inspectorBodyConfig select option:has-text("Starter Python")').count(), 0)
                    self.assertEqual(page.locator('#inspectorBodyConfig select option[value="risk_scorer"]').count(), 0)
                    page.fill('#inspectorBodyConfig textarea[data-cfg-key="code"]', custom_py)
                    page.click("#nodeInspectorDrawer button:has-text('Save')")
                    page.wait_for_timeout(300)

                    # Exercise the browser's Inspector Test request and rendering.
                    # The API's real isolated Python execution is covered by the
                    # direct endpoint test above; keeping subprocess startup out
                    # of this threaded Uvicorn + Playwright test avoids a Windows
                    # child-process handle hang.
                    def _fake_test_step(route):
                        payload = json.loads(route.request.post_data or "{}")
                        test_step_posts.append(payload)
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({
                            "status": "success",
                            "duration_ms": 12,
                            "output": {"result": {"metrics": {"mean_ndvi": 0.67, "station_count": 2}}},
                            "metrics": {"mean_ndvi": 0.67, "station_count": 2},
                            "logs": [],
                        }))
                    page.route("**/api/execute/test-step", _fake_test_step)
                    page.click("#nodeInspectorDrawer button:has-text('Test')")
                    page.wait_for_function(
                        "() => (document.getElementById('inspectorBodyLogs')?.innerText || '').includes('mean_ndvi')",
                        timeout=10000,
                    )
                    self.assertEqual(len(test_step_posts), 1)
                    self.assertIn("mean_ndvi", test_step_posts[0]["node"]["data"]["generated_code"])

                    # An authorization or validation failure is displayed as a
                    # failed test, never as a successful zero millisecond run.
                    page.route(
                        "**/api/execute/test-step",
                        lambda route: route.fulfill(
                            status=403,
                            content_type="application/json",
                            body=json.dumps({"detail": "Project access denied"}),
                        ),
                    )
                    page.click("#nodeInspectorDrawer button:has-text('Test')")
                    page.wait_for_function(
                        "() => (document.getElementById('inspectorBodyLogs')?.innerText || '').includes('Project access denied')",
                        timeout=10000,
                    )
                    inspector_text = page.locator("#inspectorBodyLogs").inner_text()
                    self.assertIn("Status: error", inspector_text)
                    self.assertNotIn("Node tested in", inspector_text)

                    # Add 3rd node (Live Dashboard), persist, then test Undo & Redo buttons in UI!
                    page.evaluate(
                        """async () => {
                            await fetch(`${API_BASE}/api/projects/e2e_browser_proj/flow`, {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ flow_title: 'Browser E2E Flow', nodes, edges })
                            });
                            await addCatalogNodeToCanvas('output');
                            edges.push({ id: 'e_2_3', source: nodes[1].id, target: nodes[2].id });
                            renderCanvasGraph();
                            await fetch(`${API_BASE}/api/projects/e2e_browser_proj/flow`, {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ flow_title: 'Browser E2E Flow', nodes, edges })
                            });
                        }"""
                    )
                    self.assertEqual(page.evaluate("() => nodes.length"), 3)
                    self.assertEqual(page.evaluate("() => edges.length"), 2)

                    # Undo 1 reverts edge e_2_3 addition (3 nodes, 1 edge); Undo 2 reverts 3rd node addition (2 nodes, 1 edge)
                    undo_state = page.evaluate("async () => { const response = await projectUndo(); return { nodes: nodes.length, edges: edges.length, response }; }")
                    self.assertEqual(undo_state["response"].get("status"), "success", f"Undo had no stored revision: {undo_state}")
                    self.assertEqual({"nodes": undo_state["nodes"], "edges": undo_state["edges"]}, {"nodes": 3, "edges": 1})
                    undo_state = page.evaluate("async () => { const response = await projectUndo(); return { nodes: nodes.length, edges: edges.length, response }; }")
                    self.assertEqual(undo_state["response"].get("status"), "success", f"Second undo had no stored revision: {undo_state}")
                    self.assertEqual({"nodes": undo_state["nodes"], "edges": undo_state["edges"]}, {"nodes": 2, "edges": 1})
                    # Redo twice restores 3 nodes and 2 edges
                    redo_state = page.evaluate("async () => { const response = await projectRedo(); return { nodes: nodes.length, edges: edges.length, response }; }")
                    self.assertEqual(redo_state["response"].get("status"), "success", f"Redo had no stored revision: {redo_state}")
                    self.assertEqual({"nodes": redo_state["nodes"], "edges": redo_state["edges"]}, {"nodes": 3, "edges": 1})
                    redo_state = page.evaluate("async () => { const response = await projectRedo(); return { nodes: nodes.length, edges: edges.length, response }; }")
                    self.assertEqual(redo_state["response"].get("status"), "success", f"Second redo had no stored revision: {redo_state}")
                    self.assertEqual({"nodes": redo_state["nodes"], "edges": redo_state["edges"]}, {"nodes": 3, "edges": 2})

                    # A real Studio user must approve an over-budget cloud
                    # download before the durable worker run resumes.
                    budget_state = {"resumed": False, "resume_posts": [], "dialogs": []}
                    budget_node_id = page.evaluate("() => nodes[0].id")
                    page.route(
                        "**/api/jobs/run-pipeline",
                        lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"run_id": "run_approval_e2e"})),
                    )
                    def _budget_run(route):
                        if route.request.method == "POST":
                            payload = json.loads(route.request.post_data or "{}")
                            budget_state["resume_posts"].append(payload)
                            budget_state["resumed"] = True
                            route.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "running", "run_id": "run_approval_e2e"}))
                            return
                        if budget_state["resumed"]:
                            job = {
                                "node_id": budget_node_id, "status": "completed", "attempt": 2,
                                "result": {"outputs": {"data": {"metrics": {"transferred_bytes": 2 * 1024 * 1024}}}},
                                "logs": [],
                            }
                            status = "completed"
                        else:
                            job = {
                                "node_id": budget_node_id, "status": "waiting", "attempt": 1,
                                "resume_token": "opaque_budget_resume_token",
                                "result": {"outputs": {"wait": {"mode": "approval", "budget_details": {
                                    "project_id": "e2e_browser_proj", "provider": "aws_s3", "bucket": "science-data",
                                    "object_key": "dem/elevation.tif", "budget": "download_size", "requested_bytes": 2 * 1024 * 1024,
                                }}}},
                                "logs": [],
                            }
                            status = "waiting"
                        route.fulfill(status=200, content_type="application/json", body=json.dumps({"run_id": "run_approval_e2e", "status": status, "jobs": [job]}))
                    page.route("**/api/jobs/run/run_approval_e2e", _budget_run)
                    page.route("**/api/jobs/run/run_approval_e2e/resume", _budget_run)
                    page.on("dialog", lambda dialog: (budget_state["dialogs"].append(dialog.message), dialog.accept()))
                    page.evaluate("() => { window.__budgetRunPromise = executeWorkflow(true); }")
                    budget_button = page.get_by_role("button", name="Approve this download")
                    budget_button.wait_for(timeout=10000)
                    budget_button.click()
                    page.evaluate("() => window.__budgetRunPromise")
                    self.assertEqual(budget_state["resume_posts"], [{"token": "opaque_budget_resume_token"}])
                    self.assertIn("elevation.tif", budget_state["dialogs"][0])
                    self.assertIn("2.00 MiB", budget_state["dialogs"][0])

                    # Execute full 3-node pipeline so OutputDashboardNode renders live dashboard
                    exec_res = page.evaluate(
                        """async () => {
                            nodes[2].data = nodes[2].data || {};
                            nodes[2].data.config = {
                                ...(nodes[2].data.config || {}),
                                project_id: 'e2e_browser_proj',
                                output_mode: 'dashboard',
                                render_mode: 'instant_no_ai'
                            };
                            nodes[2].parameters = {
                                ...(nodes[2].parameters || {}),
                                ...nodes[2].data.config
                            };
                            const r = await fetch(`${API_BASE}/api/execute/pipeline`, {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ nodes, edges, context: { project_id: 'e2e_browser_proj' } })
                            });
                            return {result: await r.json(), output_node_id: nodes[2].id};
                        }"""
                    )
                    self.assertEqual(exec_res["result"]["status"], "success")
                    output_result = exec_res["result"].get("results", {}).get(exec_res["output_node_id"], {})
                    snapshot = output_result.get("output") or output_result.get("outputs", {}).get("output") or {}
                    self.assertEqual((snapshot.get("metrics") or {}).get("mean_ndvi"), 0.67, f"Pipeline output did not retain its observed metrics: {output_result}")
                    live_snapshot = page.evaluate("""async () => {
                        const response = await fetch('/api/apps/e2e_browser_proj/live', { cache: 'no-store' });
                        const payload = await response.json();
                        return { status: response.status, metrics: payload.dashboard?.metrics || {}, dashboard: payload.dashboard };
                    }""")
                    self.assertEqual(live_snapshot["metrics"].get("mean_ndvi"), 0.67, f"Per-project live API lost output metrics: {live_snapshot}")

                    artifact_dir = REPO_ROOT / "docs" / "validation_artifacts"
                    artifact_dir.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(artifact_dir / "post_refactor_connectivity_e2e.png"))
                    browser.close()

                # Verify generated project dashboard in BrowserDashboardVerifier
                dash_ver = BrowserDashboardVerifier().verify_url(
                    f"{base_url}/e2e_browser_proj/dashboard",
                )
                self.assertTrue(dash_ver["ok"], f"Dashboard browser verification failed: {dash_ver}")
                self.assertEqual(page_errors, [], f"Uncaught JS errors in Studio UI: {page_errors}")
                self.assertEqual(server_500s, [], f"HTTP 500 responses during Studio E2E: {server_500s}")
            finally:
                srv.should_exit = True
                th.join(timeout=5)
                if old_proj_dir is None:
                    os.environ.pop("CALDREXA_PROJECTS_DIR", None)
                else:
                    os.environ["CALDREXA_PROJECTS_DIR"] = old_proj_dir

    def test_pipeline_executor_and_mcp_enforce_verigeo_without_bypass(self):
        from core.pipeline_engine import CaldrexaPipelineExecutor
        import mcp_server

        bad_code = (
            "def run(inputs, config, ctx):\n"
            "    ctx.log('Authorization: Bearer secret_leak_abc')\n"
            "    bad_fc = {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': {'malformed': True}}]}\n"
            "    return {'outputs': {'result': {'geojson': bad_fc}}}\n"
        )
        nodes = [{"id": "p1", "type": "python_process", "data": {"node_type": "python_process", "config": {"code": bad_code}}}]
        # Even if caller passes verify_verigeo=False, VeriGeo must still run and reject invalid geometry.
        res = CaldrexaPipelineExecutor().execute_graph(nodes, [], context={"verify_verigeo": False})
        self.assertEqual(res["status"], "failed")
        self.assertIn("p1", res.get("verigeo_reports", {}))
        self.assertFalse(res["verigeo_reports"]["p1"]["ok"])
        log_blob = json.dumps(res.get("logs", []))
        self.assertNotIn("secret_leak_abc", log_blob)
        self.assertIn("[REDACTED]", log_blob)

        # MCP caldrexa_execute_code enforces VeriGeo and rejects invalid output by default.
        mcp_code = (
            "def execute_node(inputs=None, user_files=None, config=None):\n"
            "    return {'type': 'FeatureCollection', 'features': [{'type': 'Feature', 'properties': {}, 'geometry': {'malformed': True}}]}\n"
        )
        mcp_res = json.loads(mcp_server.caldrexa_execute_code(mcp_code, "{}"))
        self.assertEqual(mcp_res["status"], "error")
        self.assertIn("verigeo_verification", mcp_res)
        self.assertFalse(mcp_res["verigeo_verification"]["ok"])
        self.assertNotIn("result", mcp_res)

        # MCP caldrexa_train_model never returns fabricated training metrics
        train_res = json.loads(mcp_server.caldrexa_train_model("n1"))
        self.assertEqual(train_res["status"], "not_implemented")
        self.assertNotIn("final_accuracy", train_res)


if __name__ == "__main__":
    unittest.main()
