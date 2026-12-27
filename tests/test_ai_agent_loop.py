# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from core.ai_agent_loop import (
    get_compact_node_catalog,
    parse_structured_actions,
    validate_workflow_against_catalog,
)


def test_compact_node_catalog_has_schemas():
    cat = get_compact_node_catalog()
    types = {c["node_type"] for c in cat}
    assert "trigger" in types
    assert "data_source" in types
    assert "python_process" in types
    assert "output_dashboard" in types


def test_validate_workflow_catches_unregistered_and_bad_edges():
    bad = validate_workflow_against_catalog(
        [{"id": "n1", "type": "nonexistent_node", "data": {"config": {}}}],
        [{"source": "n1", "target": "missing"}],
    )
    assert not bad["valid"]
    assert len(bad["errors"]) == 2

    good = validate_workflow_against_catalog(
        [
            {"id": "n1", "type": "trigger", "data": {"config": {}}},
            {"id": "n2", "type": "output_dashboard", "data": {"config": {}}},
        ],
        [{"source": "n1", "target": "n2"}],
    )
    assert good["valid"]


def test_parse_structured_actions_extracts_tags():
    raw = 'Done.\n<caldrexa-action type="build_workflow" path="flow.json">{"nodes": []}</caldrexa-action>'
    actions = parse_structured_actions(raw)
    assert len(actions) == 1
    assert actions[0]["type"] == "build_workflow"
    assert actions[0]["path"] == "flow.json"
    assert actions[0]["payload"] == {"nodes": []}
