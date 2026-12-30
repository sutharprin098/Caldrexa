# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from core.project_store import load_project_flow, save_project_flow


def test_concurrent_project_flow_saves_are_serialized(tmp_path, monkeypatch):
    monkeypatch.setenv("CALDREXA_PROJECTS_DIR", str(tmp_path))

    def save(revision: int) -> None:
        save_project_flow("parallel-save", {
            "flow_title": "Parallel save test",
            "revision": revision,
            "nodes": [{"id": f"node-{revision}", "type": "trigger", "data": {"config": {}}}],
            "edges": [],
        })

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(save, range(100)))

    flow = load_project_flow("parallel-save")
    assert flow["revision"] in range(100)
    assert len(flow["nodes"]) == 1
    assert flow["nodes"][0]["id"] == f"node-{flow['revision']}"
