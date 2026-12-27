# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Playwright headless Chromium E2E test for Caldrexa dashboards."""
from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

from core.browser_verifier import BrowserDashboardVerifier


def test_playwright_dashboard_verifier_passes_clean_and_flags_nan():
    good_html = (
        "<!doctype html><html><head><title>Live Geo</title></head><body>"
        "<div class='kpi-card' data-widget-type='kpi'>Observed Count: 42</div>"
        "<canvas id='chart' width='300' height='150'></canvas>"
        "</body></html>"
    )
    bad_html = "<!doctype html><html><body><div>Metric: NaN undefined</div></body></html>"
    empty_shell_html = "<!doctype html><html><body><div>Loading dashboard...</div></body></html>"

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = (good_html if self.path == "/good" else (empty_shell_html if self.path == "/empty" else bad_html)).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        v = BrowserDashboardVerifier()
        res_good = v.verify_url(f"http://127.0.0.1:{port}/good", expected_metrics={"count": 42})
        assert res_good["ok"], res_good
        assert res_good["data_fidelity"]["matched"] == 1
        assert res_good["rendered_widgets"]["visible_canvases"] == 1

        # Missing expected metric must fail dashboard verification
        res_missing = v.verify_url(f"http://127.0.0.1:{port}/good", expected_metrics={"missing_kpi": 999})
        assert not res_missing["ok"]
        assert res_missing["data_fidelity"]["missing"] == ["missing_kpi=999"]

        # Empty shell with zero rendered widgets must fail dashboard verification
        res_empty = v.verify_url(f"http://127.0.0.1:{port}/empty")
        assert not res_empty["ok"]

        res_bad = v.verify_url(f"http://127.0.0.1:{port}/bad")
        assert not res_bad["ok"]
        assert "NaN" in res_bad["data_fidelity"]["bad_tokens"]
    finally:
        server.shutdown()
        server.server_close()
