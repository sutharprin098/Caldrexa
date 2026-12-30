# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from unittest.mock import Mock

import pytest

from core.autonomous_agent import AgentPlanningError, AutonomousWorkflowAgent


def _graph():
    return {
        "nodes": [
            {"id": "trigger_1", "type": "trigger", "data": {"title": "Start", "config": {}}},
            {"id": "dash_1", "type": "output_dashboard", "data": {"title": "Results", "config": {}}},
        ],
        "edges": [{"source": "trigger_1", "target": "dash_1"}],
    }


def test_agent_rejects_unregistered_model_capability():
    router = Mock()
    router.is_configured.return_value = True
    router.chat_completion.return_value = '{"nodes":[{"id":"n1","type":"made_up","data":{"config":{}}}],"edges":[]}'
    agent = AutonomousWorkflowAgent(router=router)
    with pytest.raises(AgentPlanningError, match="failed validation"):
        agent.plan("do something new")


def test_agent_plan_uses_catalog_and_returns_valid_graph():
    router = Mock()
    router.is_configured.return_value = True
    router.chat_completion.return_value = '{"intent":"show results","nodes":' + str(_graph()["nodes"]).replace("'", '"') + ',"edges": [{"source":"trigger_1","target":"dash_1"}]}'
    agent = AutonomousWorkflowAgent(router=router)
    result = agent.plan("show results")
    assert result["status"] == "ready"
    assert result["validation"]["valid"]
    assert {n["type"] for n in result["nodes"]} == {"trigger", "output"}


def test_agent_uses_local_api_registry_for_non_api_workflow_requests():
    agent = AutonomousWorkflowAgent(router=Mock())

    class Registry:
        def __init__(self):
            self.live_discovery_calls = 0

        def find_matching_apis(self, request):
            return [{"api_id": "verified-weather", "verified_at": "2026-01-01T00:00:00Z"}]

        def discover(self, request, explicit):
            self.live_discovery_calls += 1
            return {"registered": [], "explicit": [], "researched": []}

    registry = Registry()
    agent.api_registry = registry
    result = agent.discover_apis("Compute NDVI from Sentinel-2 for Punjab")
    assert result["registered"][0]["api_id"] == "verified-weather"
    assert result["researched"] == []
    assert registry.live_discovery_calls == 0


@pytest.mark.parametrize("api_query", [
    "Find an API endpoint for air quality",
    "Probe https://example.com/data.json",
])
def test_agent_keeps_live_discovery_for_explicit_api_requests(api_query):
    agent = AutonomousWorkflowAgent(router=Mock())

    class Registry:
        def __init__(self):
            self.calls = []

        def find_matching_apis(self, request):
            return []

        def discover(self, request, explicit):
            self.calls.append((request, explicit))
            return {"registered": [], "explicit": [], "researched": []}

    registry = Registry()
    agent.api_registry = registry
    agent.discover_apis(api_query)
    assert len(registry.calls) == 1


def test_execute_with_repair_stops_repeated_same_error():
    executor = Mock()
    executor.execute_graph.return_value = {
        "status": "failed",
        "logs": [{"status": "failed", "error": "missing input"}],
    }
    agent = AutonomousWorkflowAgent(router=Mock(), executor=executor)
    repair = Mock(return_value=_graph())
    result = agent.execute_with_repair(_graph(), repair=repair, max_repairs=3)
    assert result["status"] == "failed"
    assert len(result["history"]) == 1
    repair.assert_called_once()


def test_invalid_port_is_reported():
    validation = AutonomousWorkflowAgent.validate(
        [{"id": "n1", "type": "trigger", "data": {"config": {}}}, {"id": "n2", "type": "output_dashboard", "data": {"config": {}}}],
        [{"source": "n1", "target": "n2", "sourceHandle": "does_not_exist"}],
    )
    assert not validation["valid"]
    assert any("output port" in error for error in validation["errors"])


def test_custom_python_runs_isolated_and_rejects_unsafe_imports():
    from core.code_sandbox import CodePolicyError, execute_isolated_python

    result = execute_isolated_python(
        "def run(inputs, config, ctx):\n    ctx.log('computed')\n    return {'value': inputs['x'] + 1}\n",
        {"x": 4},
    )
    assert result["result"]["value"] == 5
    assert result["logs"][0]["message"] == "computed"
    with pytest.raises(CodePolicyError):
        execute_isolated_python("import subprocess\ndef run(inputs, config, ctx):\n    return {}\n")
