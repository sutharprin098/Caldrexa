# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import pytest
from unittest.mock import Mock
from core.nodes.base import NodeRegistry, NodeResult
from core.pipeline_engine import CaldrexaPipelineExecutor


@pytest.mark.parametrize("kind", ["catalog", "python", "gas_agent"])
@pytest.mark.parametrize("tries,expected", [(1, "failed"), (2, "success")])
def test_node_attempt_budget(kind, tries, expected, monkeypatch, tmp_path):
    engine = CaldrexaPipelineExecutor()
    data = {"config": {"max_tries": tries}}
    if kind == "catalog":
        run = Mock(side_effect=[NodeResult(status="failed", error="offline"), NodeResult(status="success")])
        monkeypatch.setattr(NodeRegistry, "create", lambda _: Mock(run=run))
    else:
        run = Mock(side_effect=[{"status": "error", "error": "offline"}, {"status": "success"}])
        if kind == "python":
            data["generated_code"] = "result = {}"
            monkeypatch.setattr(engine.compiler, "execute_custom_code", run)
        else:
            data["gas_agent"] = "spatial_analysis_agent"
            monkeypatch.setattr("core.gas_bridge.CaldrexaGasBridge", lambda: Mock(execute_gas_task=run))
    result = engine.execute_graph([{"id": "one", "type": kind, "data": data}], [], {"work_dir": str(tmp_path)})
    assert result["status"] == expected
    assert run.call_count == tries
    if tries == 2:
        assert result["logs"][0]["retries"] == [1]
    else:
        assert result["results"]["one"]["error"] == "offline"
