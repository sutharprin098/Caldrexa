# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Playwright headless Chromium dashboard verifier for autonomous testing & self-repair."""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional


class BrowserDashboardVerifier:
    """Renders a Caldrexa dashboard in headless Chromium and audits errors, DOM, and data fidelity."""

    def verify_url(
        self,
        url: str,
        expected_metrics: Optional[Dict[str, Any]] = None,
        screenshot_path: Optional[str] = None,
        timeout_ms: int = 20000,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        console_errors: List[str] = []
        page_errors: List[str] = []
        failed_requests: List[Dict[str, Any]] = []
        rendered_widgets: Dict[str, Any] = {}
        data_fidelity: Dict[str, Any] = {"checked": 0, "matched": 0, "missing": [], "bad_tokens": []}

        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            return {"ok": False, "error": f"Playwright is not installed: {exc}"}

        http_status = None
        body_text = ""
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                try:
                    page = browser.new_page(viewport={"width": 1280, "height": 800})
                    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                    page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                    page.on(
                        "response",
                        lambda resp: failed_requests.append({"url": resp.url, "status": resp.status})
                        if resp.status >= 400 and "favicon" not in resp.url.lower()
                        else None,
                    )
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                    http_status = resp.status if resp else None
                    try:
                        page.wait_for_load_state("networkidle", timeout=5000)
                    except Exception:
                        pass
                    page.wait_for_timeout(800)
                    if expected_metrics and isinstance(expected_metrics, dict):
                        probe_vals = [
                            str(v)
                            for v in expected_metrics.values()
                            if v is not None and not isinstance(v, (dict, list))
                        ]
                        if probe_vals:
                            try:
                                page.wait_for_function(
                                    "(vals) => vals.some(v => (document.body.innerText || '').includes(v))",
                                    arg=probe_vals,
                                    timeout=4000,
                                )
                            except Exception:
                                pass

                    body_text = (page.inner_text("body") or "").strip()
                    rendered_widgets = page.evaluate(
                        """() => {
                            const box = (el) => {
                                if (!el) return null;
                                const r = el.getBoundingClientRect();
                                return { width: Math.round(r.width), height: Math.round(r.height) };
                            };
                            const canvases = Array.from(document.querySelectorAll('canvas')).map(box);
                            const svgs = Array.from(document.querySelectorAll('svg')).length;
                            const tables = Array.from(document.querySelectorAll('table')).length;
                            const mapEl = document.querySelector('#map, .leaflet-container');
                            const recordCards = document.querySelectorAll('#records-list > *, #records-list [data-record]').length;
                            return {
                                title: document.title || '',
                                body_length: (document.body.innerText || '').trim().length,
                                has_map: !!mapEl,
                                map_box: box(mapEl),
                                canvas_count: canvases.length,
                                visible_canvases: canvases.filter(c => c && c.width > 0 && c.height > 0).length,
                                svg_count: svgs,
                                table_count: tables,
                                record_cards: recordCards,
                                kpi_cards: document.querySelectorAll('[data-widget-type="kpi"], .kpi-card, #kpi-grid > *').length,
                            };
                        }"""
                    )

                    if screenshot_path:
                        os.makedirs(os.path.dirname(screenshot_path) or ".", exist_ok=True)
                        page.screenshot(path=screenshot_path, full_page=True)
                finally:
                    browser.close()
        except Exception as exc:
            return {
                "ok": False,
                "url": url,
                "error": str(exc),
                "console_errors": console_errors,
                "page_errors": page_errors,
                "failed_requests": failed_requests,
                "elapsed_seconds": round(time.monotonic() - started, 3),
            }

        # Check for leaked placeholder/NaN/undefined tokens in visible text.
        for bad_tok in ("NaN", "undefined", "[object Object]"):
            if bad_tok in body_text:
                data_fidelity["bad_tokens"].append(bad_tok)

        if expected_metrics and isinstance(expected_metrics, dict):
            for key, val in expected_metrics.items():
                if val is None or isinstance(val, (dict, list)):
                    continue
                data_fidelity["checked"] += 1
                sval = str(val)
                if sval in body_text or (isinstance(val, float) and f"{val:.1f}" in body_text) or (isinstance(val, float) and f"{val:.2f}" in body_text):
                    data_fidelity["matched"] += 1
                else:
                    data_fidelity["missing"].append(f"{key}={val}")

        # External third-party CDN/tile blocks shouldn't hide local app bugs,
        # so track local API failures separately from remote asset warnings.
        local_failures = [r for r in failed_requests if "127.0.0.1" in r["url"] or "localhost" in r["url"]]
        has_rendered_widget = bool(
            rendered_widgets.get("has_map")
            or rendered_widgets.get("visible_canvases", 0) > 0
            or rendered_widgets.get("svg_count", 0) > 0
            or rendered_widgets.get("table_count", 0) > 0
            or rendered_widgets.get("record_cards", 0) > 0
            or rendered_widgets.get("kpi_cards", 0) > 0
        )
        ok = (
            http_status == 200
            and not console_errors
            and not page_errors
            and not local_failures
            and not data_fidelity["bad_tokens"]
            and not data_fidelity["missing"]
            and rendered_widgets.get("body_length", 0) > 0
            and has_rendered_widget
        )
        return {
            "ok": ok,
            "url": url,
            "http_status": http_status,
            "console_errors": console_errors,
            "page_errors": page_errors,
            "failed_requests": failed_requests,
            "local_failures": local_failures,
            "rendered_widgets": rendered_widgets,
            "data_fidelity": data_fidelity,
            "screenshot_path": screenshot_path,
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
