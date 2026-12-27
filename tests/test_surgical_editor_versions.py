# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Tests for Lovable-style surgical patching and persistent version history/undo/redo/rollback."""
from __future__ import annotations

from core.surgical_editor import apply_dashboard_patch, apply_workflow_patch
from core.version_store import commit_revision, diff_revisions, list_revisions, redo, rollback, undo


def test_surgical_workflow_patch_preserves_unaffected_nodes():
    nodes = [
        {"id": "n1", "type": "trigger", "position": {"x": 0, "y": 0}, "data": {"title": "Start", "config": {"mode": "manual"}}},
        {"id": "n2", "type": "python_process", "position": {"x": 220, "y": 0}, "data": {"title": "Step A", "config": {"code": "def run(inputs, config, ctx): return inputs"}}},
    ]
    edges = [{"id": "e1", "source": "n1", "target": "n2", "sourceHandle": "event", "targetHandle": "data"}]
    res = apply_workflow_patch(
        nodes,
        edges,
        {
            "add_nodes": [
                {"id": "n3", "type": "output_dashboard", "data": {"title": "Dash", "config": {}}},
            ],
            "add_edges": [
                {"source": "n2", "target": "n3", "sourceHandle": "result", "targetHandle": "result"},
            ],
        },
    )
    assert res["status"] == "success"
    assert res["diff"]["added"] == ["n3"]
    assert set(res["diff"]["preserved"]) == {"n1", "n2"}
    assert res["nodes"][0] == nodes[0]
    assert res["nodes"][1] == nodes[1]


def test_surgical_workflow_patch_rejects_invalid_node_type():
    res = apply_workflow_patch(
        [],
        [],
        {"add_nodes": [{"id": "bad1", "type": "nonexistent_node", "data": {"config": {}}}]},
    )
    assert res["status"] == "invalid_patch"
    assert res["errors"]


def test_surgical_dashboard_patch_preserves_unaffected_widgets():
    spec = {
        "title": "Demo",
        "theme": "dark_ops",
        "components": [
            {"id": "w_map", "type": "interactive_map", "title": "Map"},
            {"id": "w_kpi", "type": "kpi_grid", "title": "KPIs"},
        ],
    }
    res = apply_dashboard_patch(
        spec,
        {
            "update_components": [{"id": "w_kpi", "title": "Key Indicators"}],
            "add_components": [{"id": "w_tbl", "type": "data_table", "title": "Records"}],
        },
    )
    assert res["status"] == "success"
    assert res["diff"]["preserved"] == ["w_map"]
    assert res["diff"]["updated"] == ["w_kpi"]
    assert res["diff"]["added"] == ["w_tbl"]


def test_version_store_undo_redo_rollback(tmp_path, monkeypatch):
    import core.project_store as ps

    monkeypatch.setattr(ps, "PROJECTS_ROOT", str(tmp_path))
    pid = "test_rev_proj"

    r1 = commit_revision(pid, flow={"nodes": [{"id": "n1", "type": "trigger", "data": {"config": {}}}], "edges": []}, summary="Initial")
    r2 = commit_revision(pid, flow={"nodes": [{"id": "n1", "type": "trigger", "data": {"config": {}}}, {"id": "n2", "type": "python_process", "data": {"config": {}}}], "edges": []}, summary="Add n2")
    assert list_revisions(pid)["head_rev_id"] == r2["rev_id"]
    diff = diff_revisions(pid, r1["rev_id"], r2["rev_id"])
    assert diff["flow"]["added_nodes"] == ["n2"]

    u = undo(pid)
    assert u["status"] == "success" and u["head_rev_id"] == r1["rev_id"]
    assert len(u["flow"]["nodes"]) == 1

    rd = redo(pid)
    assert rd["status"] == "success" and rd["head_rev_id"] == r2["rev_id"]
    assert len(rd["flow"]["nodes"]) == 2

    rb = rollback(pid, r1["rev_id"])
    assert rb["status"] == "success" and rb["rolled_back_to"] == r1["rev_id"]
    assert len(rb["flow"]["nodes"]) == 1
