# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from unittest.mock import patch

import pytest

from core.ai_agent_loop import get_compact_node_catalog
from core.autonomous_agent import AutonomousWorkflowAgent
from core.api_registry import DynamicApiRegistry
from core.dynamic_compiler import DynamicCompilerEngine, InvalidAlertCondition
from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import DataSourceNode, HumanApprovalNode, LoopNode, WaitNode
from core.pipeline_engine import CaldrexaPipelineExecutor
from core.visualization_registry import VisualizationRegistry


def test_registry_exposes_control_and_execution_metadata():
    catalog = get_compact_node_catalog()
    by_type = {item["node_type"]: item for item in catalog}
    assert set(by_type) == {"trigger", "data", "processing", "logic", "storage", "output"}
    assert {"wait", "loop", "merge", "branching"}.issubset(set(by_type["logic"]["capabilities"]))
    assert "execution_requirements" in by_type["logic"]
    assert any(port["name"] == "item" for port in by_type["logic"]["outputs"])


def test_data_source_has_no_geographic_or_provider_default():
    fields = {field.name: field for field in DataSourceNode.config_schema}
    assert fields["source"].default == ""
    assert fields["collection"].default == ""
    assert fields["bbox"].default == ""


def test_alert_metric_resolution_uses_observed_schema_only():
    parsed = DynamicCompilerEngine._parse_alert_threshold(
        "alert when rainfall exceeds 100",
        {"numeric_metrics": ["rainfall_mm", "temperature_c"]},
    )
    assert parsed["metric_key"] == "rainfall_mm"
    try:
        DynamicCompilerEngine._parse_alert_threshold("alert when rainfall exceeds 100", {})
    except InvalidAlertCondition:
        pass
    else:
        raise AssertionError("unknown alert metrics must not be accepted")


def test_one_time_plan_has_no_placeholder_trigger(monkeypatch):
    plan = {
        "title": "One Time Data Check",
        "location_name": "Unknown Place",
        "bbox": "1,2,3,4",
        "source_type": "custom_adapter",
        "sources": [{"source_type": "custom_adapter", "collection": "observed", "label": "Observed input"}],
        "needs_trigger": False,
        "needs_python": False,
        "needs_dashboard": False,
    }
    monkeypatch.setattr(DynamicCompilerEngine, "_native_agent_enabled", staticmethod(lambda: False))
    with patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=plan), patch.object(DynamicCompilerEngine, "_research_online_context", return_value=""):
        result = DynamicCompilerEngine().synthesize_flow("fetch one time from an unknown place")
    assert not any(node["type"] == "trigger" for node in result["nodes"])


def test_wait_approval_and_loop_are_bounded():
    ctx = ExecutionContext(run_id="r", job_id="j", node_id="n", work_dir=".")
    assert WaitNode().run({}, {"mode": "approval"}, ctx).status == "waiting"
    assert HumanApprovalNode().run({"_resume_requested": True}, {}, ctx).status == "success"
    result = LoopNode().run({"items": [1, 2, 3]}, {"max_iterations": 2}, ctx)
    assert result.outputs["item"] == [1, 2]
    assert result.outputs["done"]["truncated"] is True


def test_synchronous_executor_preserves_waiting_state():
    nodes = [{"id": "wait", "type": "wait", "data": {"title": "Approval", "config": {"mode": "approval"}}}]
    result = CaldrexaPipelineExecutor().execute_graph(nodes, [], {"mode": "manual"})
    assert result["status"] == "waiting"
    assert result["results"]["wait"]["wait"]["mode"] == "approval"


def test_visualization_selection_never_invents_chart_without_data():
    empty = VisualizationRegistry.choose({"metrics": {}, "chart": {}, "table": []})
    assert empty["chart_type"] == "none"
    observed = VisualizationRegistry.choose({"metrics": {"rain": 3}, "chart": {"labels": ["a", "b"], "values": [1, 2]}})
    assert observed["chart_type"] in {"bar", "line"}


def test_isolated_python_allows_only_explicit_dependency_roots():
    from core.code_sandbox import CodePolicyError, execute_isolated_python

    code = "import fractions\ndef run(inputs, config, ctx):\n    return {'value': str(fractions.Fraction(1, 3))}\n"
    assert execute_isolated_python(code)["result"]["value"] == "1/3"
    with pytest.raises(CodePolicyError):
        execute_isolated_python("import pathlib\ndef run(inputs, config, ctx):\n    return {}\n")


def test_api_discovery_probes_explicit_endpoint_without_guessing(monkeypatch):
    registry = DynamicApiRegistry()
    monkeypatch.setenv("CALDREXA_DISABLE_WEB_DISCOVERY", "1")
    monkeypatch.setattr(registry, "probe_endpoint", lambda url, *args, **kwargs: {"status": "HTTP 200 Active", "schema_keys": ["value"], "format": "JSON"})
    result = registry.discover("unknown integration", ["https://example.test/data"])
    assert result["explicit"][0]["verified"] is True
    assert result["registered"] == [] or all(item.get("verified") for item in result["registered"])


def test_add_boundary_creates_a_real_geometry_layer_without_replacing_existing_nodes(monkeypatch):
    monkeypatch.setattr(DynamicCompilerEngine, "_native_agent_enabled", staticmethod(lambda: False))
    existing = [{"id": "weather", "type": "data_source", "data": {"title": "Weather", "node_type": "data_source", "config": {"source": "open_meteo", "collection": "forecast", "bbox": "1,2,3,4"}}}]
    result = DynamicCompilerEngine().modify_flow(existing, [], "Add Pakistan boundary")
    assert result["status"] == "success"
    assert {node["id"] for node in result["nodes"]} >= {"weather"}
    boundary = next(node for node in result["nodes"] if node["id"] != "weather")
    assert boundary["data"]["config"]["collection"] == "boundary"
    assert boundary["data"]["config"]["place_name"] == "Pakistan"
    assert result["action_result"]["created_objects"]


def test_add_never_mutates_existing_input_and_update_preserves_id(monkeypatch):
    monkeypatch.setattr(DynamicCompilerEngine, "_native_agent_enabled", staticmethod(lambda: False))
    existing = [{"id": "weather", "type": "data_source", "data": {"title": "Weather", "node_type": "data_source", "config": {"source": "open_meteo", "collection": "forecast", "bbox": "1,2,3,4"}}}]
    added = DynamicCompilerEngine().modify_flow(existing, [], "Add another data source")
    assert len(added["nodes"]) == 2
    assert added["nodes"][0]["id"] == "weather"
    updated = DynamicCompilerEngine().modify_flow(existing, [], "Update weather node bbox to 1,2,4,5")
    assert [node["id"] for node in updated["nodes"]] == ["weather"]
    assert updated["nodes"][0]["data"]["config"]["bbox"] == "1,2,4,5"
    assert updated["action_result"]["updated_objects"] == ["weather"]


def test_boundary_node_returns_polygon_geometry(monkeypatch):
    polygon = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"name": "Pakistan"}, "geometry": {"type": "Polygon", "coordinates": [[[60, 23], [61, 23], [61, 24], [60, 23]]]}}]}
    monkeypatch.setattr(DataSourceNode, "_http_json", lambda self, url, *args, **kwargs: polygon)
    ctx = ExecutionContext(run_id="r", job_id="j", node_id="boundary", work_dir=".")
    result = DataSourceNode().run({}, {"source": "openstreetmap", "collection": "boundary", "place_name": "Pakistan", "bbox": ""}, ctx)
    assert result.status == "success"
    assert result.outputs["data"]["features"][0]["geometry"]["type"] == "Polygon"
    assert result.outputs["data"]["features"][0]["properties"]["layer_type"] == "boundary"


def test_action_engine_updates_only_alert_threshold_and_adds_dashboard_component(monkeypatch):
    monkeypatch.setattr(DynamicCompilerEngine, "_native_agent_enabled", staticmethod(lambda: False))
    nodes = [
        {"id": "alert_1", "type": "alert", "data": {"title": "Rain Alert", "node_type": "alert", "config": {"metric_key": "rainfall", "threshold": 10, "condition": "gt"}}},
        {"id": "dashboard_1", "type": "output_dashboard", "data": {"title": "Dashboard", "node_type": "output_dashboard", "config": {"project_id": "p", "chart_type": "auto"}}},
    ]
    updated = DynamicCompilerEngine().modify_flow(nodes, [], "Update existing alert threshold to 25")
    assert updated["nodes"][0]["id"] == "alert_1"
    assert updated["nodes"][0]["data"]["config"]["threshold"] == 25.0
    chart = DynamicCompilerEngine().modify_flow(nodes, [], "Add a rainfall chart to the dashboard")
    components = chart["nodes"][1]["data"]["config"]["visualization_components"]
    assert any(item["type"] == "chart" for item in components)
    assert chart["action_result"]["created_objects"]


def test_boundary_request_can_build_a_real_boundary_workflow_without_ai_provider(monkeypatch):
    monkeypatch.setattr(DynamicCompilerEngine, "_native_agent_enabled", staticmethod(lambda: False))
    with patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=None), patch.object(DynamicCompilerEngine, "_research_online_context", return_value=""):
        flow = DynamicCompilerEngine().synthesize_flow("Add Pakistan boundary")
    source = next(node for node in flow["nodes"] if node["type"] == "data")
    assert source["data"]["config"]["collection"] == "boundary"
    assert source["data"]["config"]["place_name"] == "Pakistan"
    assert source["data"]["config"]["bbox"] == ""


def test_multiple_add_actions_create_multiple_registered_nodes_and_valid_edges(monkeypatch):
    monkeypatch.setattr(DynamicCompilerEngine, "_native_agent_enabled", staticmethod(lambda: False))
    source = [{"id": "source", "type": "data_source", "data": {"title": "Source", "node_type": "data_source", "config": {"source": "x", "collection": "y", "bbox": "1,2,3,4"}}}]
    result = DynamicCompilerEngine().modify_flow(source, [], "Add a new alert node and a Python processing step")
    assert result["status"] == "success"
    assert {node["type"] for node in result["nodes"]} >= {"data", "output", "processing"}
    assert all(edge["source"] in {node["id"] for node in result["nodes"]} and edge["target"] in {node["id"] for node in result["nodes"]} for edge in result["edges"])


def test_display_without_verified_geometry_does_not_claim_success(monkeypatch):
    monkeypatch.setattr(DynamicCompilerEngine, "_native_agent_enabled", staticmethod(lambda: False))
    result = DynamicCompilerEngine().modify_flow([], [], "Display a new GeoJSON layer")
    assert result["status"] == "needs_review"
    assert result["nodes"] == []
    assert result["action_result"]["execution_status"] == "needs_review"


def test_action_router_fallback_reaches_workflow_editor_without_provider(monkeypatch):
    class Unconfigured:
        def is_configured(self):
            return False
    agent = AutonomousWorkflowAgent(router=Unconfigured())
    result = agent.classify_request("Pakistan ki boundary add karo", {"has_canvas": True})
    assert result["intent"] == "workflow_edit"
    assert result["confidence"] > 0.5


def test_move_and_resize_preserve_node_identity_and_unrelated_configuration(monkeypatch):
    monkeypatch.setattr(DynamicCompilerEngine, "_native_agent_enabled", staticmethod(lambda: False))
    nodes = [{"id": "python_1", "type": "python_process", "position": {"x": 10, "y": 20}, "data": {"title": "Analysis", "node_type": "python_process", "config": {"keep": "value"}}}]
    moved = DynamicCompilerEngine().modify_flow(nodes, [], "Move Analysis to 420,260")
    assert moved["status"] == "success"
    assert moved["nodes"][0]["id"] == "python_1"
    assert moved["nodes"][0]["position"] == {"x": 420.0, "y": 260.0}
    resized = DynamicCompilerEngine().modify_flow(nodes, [], "Resize Analysis width to 640 height to 360")
    assert resized["status"] == "success"
    assert resized["nodes"][0]["style"] == {"width": 640.0, "height": 360.0}
    assert resized["nodes"][0]["data"]["config"]["keep"] == "value"


def test_long_request_tail_reaches_ai_planner(monkeypatch):
    seen = {}

    class FakeRouter:
        def is_configured(self):
            return True

        def chat_completion(self, messages, **kwargs):
            seen["user"] = messages[-1]["content"]
            return '{"title":"Complete task","source_type":"local_files","sources":[],"requires_location":false,"needs_trigger":false}'

    monkeypatch.setattr("core.ai_router.AIRouterClient", lambda: FakeRouter())
    tail = "FINAL_REQUIREMENT_KEEP_THIS_DASHBOARD_COMPONENT"
    prompt = " ".join(["Build the complete workflow and dashboard with all requested steps, sources, validation, and responsive design."] * 45) + " " + tail
    result = DynamicCompilerEngine()._ai_plan_open_request(prompt)
    assert result["title"] == "Complete task"
    assert tail in seen["user"]


def test_dashboard_actions_persist_add_move_and_resize(monkeypatch, tmp_path):
    from core.dashboard_actions import apply_dashboard_instruction

    monkeypatch.setattr("core.dashboard_synthesizer.get_project_dir", lambda project_id: str(tmp_path))
    added = apply_dashboard_instruction("p", "Add a rainfall chart to the dashboard")
    assert added["status"] == "success"
    moved = apply_dashboard_instruction("p", "Move chart widget down")
    assert moved["status"] == "success"
    resized = apply_dashboard_instruction("p", "Resize chart widget width to 8 height to 420")
    assert resized["status"] == "success"
    layout = __import__("json").loads((tmp_path / "designer_layout.json").read_text())
    chart = next(widget for widget in layout["widgets"] if widget["type"] == "chart")
    assert chart["cols"] == 8
    assert chart["height"] == 420
