"""End-to-end route tests for evidence-backed scientific reports."""
# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import server


def test_project_report_uses_latest_run_verification_and_literature():
    run = {"jobs": [{"node_id": "proc-1", "result": {"status": "completed", "metrics": {"rmse": 0.2}}}]}
    with patch("core.project_store.load_project_flow", return_value={"title": "Research methods", "prompt": "research methodology for NDVI"}), \
         patch.object(server.execution_store, "get_latest_run_for_project", return_value=run, create=True), \
         patch.object(server, "get_project_verification_reports", return_value={"reports": [{"ok": True, "r2": 0.91}]}), \
         patch("core.scientific_literature.ScientificLiteratureEngine.search_literature", return_value=[{"title": "Observed paper", "doi": "10.1/x"}]), \
         patch("core.report_generator.DynamicReportGenerator.generate_report", return_value={"status": "success"}) as generate:
        response = TestClient(server.app).post("/api/projects/research-test/report")
    assert response.status_code == 200
    args = generate.call_args.kwargs
    assert args["run_results"]["proc-1"]["metrics"]["rmse"] == 0.2
    assert args["verigeo_reports"][0]["r2"] == 0.91
    assert args["citations"][0]["doi"] == "10.1/x"
    assert args["limitations"]
