# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Dashboard synthesis avoids duplicate model calls for full HTML generation."""

from unittest.mock import Mock

from core import dashboard_synthesizer


def test_full_html_generation_skips_separate_dashboard_spec_inference(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard_synthesizer, "get_project_dir", lambda project_id: str(tmp_path / project_id))
    monkeypatch.setattr(dashboard_synthesizer, "_prepare_dashboard_html", lambda html: html)
    monkeypatch.setattr(dashboard_synthesizer, "_validate_dashboard_runtime", lambda html: None)
    monkeypatch.setattr(dashboard_synthesizer, "_inject_bridge", lambda html, project_id, build_id: html)
    inference = Mock(side_effect=AssertionError("full HTML mode must not make a separate inference call"))
    writer = Mock(return_value="<!DOCTYPE html><html><head></head><body>Live dashboard</body></html>")
    monkeypatch.setattr(dashboard_synthesizer, "_ai_infer_dashboard_spec", inference)
    monkeypatch.setattr(dashboard_synthesizer, "_llm_write_dashboard_html", writer)

    result = dashboard_synthesizer.synthesize_project_dashboard(
        project_id="dashboard_test",
        title="Live dashboard",
        prompt="Build a light dashboard with a map and time series",
        use_llm=True,
        flow={"nodes": [{"type": "output", "data": {"config": {"theme": "light_clean", "chart_type": "line"}}}]},
    )

    inference.assert_not_called()
    writer.assert_called_once()
    assert result["generator"] == "ai_html"
    assert result["ai_generated"] is True
