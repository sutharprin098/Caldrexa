# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import pytest

from core import project_store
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


@pytest.mark.skipif(os.name != "nt", reason="Windows replacement retry is Windows-specific")
def test_atomic_json_write_retries_transient_windows_access_denied(tmp_path, monkeypatch):
    target = tmp_path / "flow.json"
    original_replace = project_store.os.replace
    attempts = 0

    def fail_once(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            error = PermissionError(5, "Access is denied")
            error.winerror = 5
            raise error
        return original_replace(source, destination)

    monkeypatch.setattr(project_store.os, "replace", fail_once)
    project_store._write_json(str(target), {"revision": 7})

    assert attempts == 2
    assert json.loads(target.read_text(encoding="utf-8")) == {"revision": 7}
