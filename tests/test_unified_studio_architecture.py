# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Tests for the unified autonomous chat, six core nodes, global feeds, and root-cause self-healing."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import server as backend_server
from core.data_source_registry import DataSourceRegistry
from core.dynamic_compiler import DynamicCompilerEngine
from core.nodes.base import NodeRegistry
from core.self_healing import (
    AutonomousSelfHealer,
    _verify_immutable_requirements,
    _extract_immutable_requirements,
    reset_healing_fingerprints,
)
from core.workflow_model import SAM3_REPLICATE_MODEL, normalize_workflow


def test_six_essential_core_nodes_and_legacy_migration():
    NodeRegistry.load_builtins()
    catalog = NodeRegistry.get_catalog(include_extended=True, include_custom=False)
    by_type = {c["node_type"]: c["title"] for c in catalog}
    assert by_type == {
        "trigger": "Trigger",
        "data": "Data",
        "storage": "Storage",
        "processing": "Processing",
        "logic": "Logic",
        "output": "Output",
    }
    assert "replicate_sam3" not in by_type


    # Verify legacy specialized nodes migrate cleanly without data loss
    legacy_nodes = [
        {"id": "n1", "type": "local_data", "data": {"config": {"file_path": "a.geojson"}}},
        {"id": "n2", "type": "replicate_sam3", "data": {"config": {"prompt": "aircraft", "threshold": 0.6}}},
        {"id": "n3", "type": "condition_if", "data": {"config": {"expression": "True"}}},
        {"id": "n4", "type": "output_dashboard", "data": {"config": {"title": "Map"}}},
        {"id": "n5", "type": "alert", "data": {"config": {"condition": "gte", "metric_key": "count", "threshold": 3}}},
    ]
    legacy_edges = [
        {"source": "n1", "target": "n2"},
        {"source": "n2", "target": "n3"},
        {"source": "n3", "target": "n4", "sourceHandle": "true_out"},
        {"source": "n2", "target": "n5"},
    ]
    norm_nodes, norm_edges = normalize_workflow(legacy_nodes, legacy_edges)
    mapped = {n["id"]: n for n in norm_nodes}
    assert mapped["n1"]["type"] == "data" and mapped["n1"]["data"]["config"]["adapter"] == "local"
    assert mapped["n2"]["type"] == "processing" and mapped["n2"]["data"]["config"]["engine"] == "external_model"
    assert mapped["n2"]["data"]["config"]["model_id"] == SAM3_REPLICATE_MODEL
    assert mapped["n3"]["type"] == "logic" and mapped["n3"]["data"]["config"]["operation"] == "condition"
    assert mapped["n4"]["type"] == "output" and mapped["n4"]["data"]["config"]["output_mode"] == "dashboard"
    assert mapped["n5"]["type"] == "output" and mapped["n5"]["data"]["config"]["output_mode"] == "alert"
    assert mapped["n5"]["data"]["config"]["threshold"] == 3
    assert len(norm_edges) == 4


def test_studio_palette_and_manual_expose_only_six_universal_nodes():
    repo_root = Path(__file__).resolve().parents[1]
    studio = (repo_root / "ui" / "index.html").read_text(encoding="utf-8")
    quick_add_start = studio.index('id="emptyCanvasNotice"')
    quick_add_end = studio.index("<!-- Execution Status Pill -->", quick_add_start)
    quick_add = studio[quick_add_start:quick_add_end]
    assert re.findall(
        r"onclick=\"addCatalogNodeToCanvas\('(trigger|data|processing|logic|storage|output)'\)\"",
        quick_add,
    ) == ["trigger", "data", "processing", "logic", "storage", "output"]
    assert "+ Alerts" not in quick_add
    for obsolete_badge in ("DATA SOURCE", "PYTHON & AI", "CONTROL", "DASHBOARD", "ALERTS"):
        assert f"label: '{obsolete_badge}'" not in studio

    manual = (repo_root / "ui" / "manual.html").read_text(encoding="utf-8")
    manual_start = manual.index('id="nodeGrid"')
    manual_end = manual.index("</section>", manual_start)
    node_grid = manual[manual_start:manual_end]
    assert node_grid.count('class="node-card"') == 6
    assert all(f"<h3>{label}</h3>" in node_grid for label in (
        "Trigger", "Data", "Processing", "Logic", "Storage", "Output"
    ))

    # The first-run tour must teach the current universal-node and unified-chat UI.
    assert "chhe universal building blocks" in studio
    assert "Unified Caldrexa AI Chat" in studio
    assert "Action & Ask" not in studio
    assert "Action mode" not in studio
    assert "Ask mode" not in studio
    manual_ai = manual[manual.index('id="ai-keys"'):manual.index('id="local-access"')]
    assert "Ask Mode" not in manual_ai

    portal_docs = (repo_root / "web_portal" / "docs.html").read_text(encoding="utf-8")
    tutorial = portal_docs[portal_docs.index('id="tut-pipeline"'):portal_docs.index("</section>", portal_docs.index('id="tut-pipeline"'))]
    assert "Action</em> mode" not in tutorial
    assert all(f"<strong>{label}</strong>" in tutorial for label in ("Trigger", "Data", "Processing", "Output"))


def test_capability_driven_global_feeds_never_require_spurious_bbox():
    reg = DataSourceRegistry()
    # Global sentinels, whole-planet bboxes, and accidental bbox_query selection without a regional bbox
    for cfg in (
        {"source": "usgs_feeds"},
        {"source": "usgs_feeds", "bbox": "global"},
        {"source": "usgs_feeds", "bbox": "-180,-90,180,90", "collection": "bbox_query"},
        {"source": "usgs_feeds", "bbox": "", "collection": "bbox_query"},
        {"source": "nasa_eonet", "bbox": "worldwide"},
    ):
        res = reg.validate_config(cfg, strict_runtime=True)
        assert res["valid"] is True, f"Failed for {cfg}: {res}"
        assert res["bbox"] is None
        assert res["collection"] != "bbox_query"

    # Verify _research_online_context skips geocoding on global / USGS prompts
    ctx = DynamicCompilerEngine._research_online_context(
        "Monitor live USGS earthquakes globally over the last 24 hours for USGS"
    )
    assert "Resolved '" not in ctx

    # Verify synthesize_flow builds an executable global USGS workflow with empty bbox and preserved alert threshold
    mock_plan = {
        "title": "Global Earthquake Monitor",
        "location_name": "Global",
        "requires_location": False,
        "bbox": "Global",
        "source_type": "usgs_feeds",
        "collection": "bbox_query",
        "needs_trigger": False,
        "needs_python": True,
        "needs_dashboard": True,
        "needs_alert": True,
        "output_schema": {"numeric_metrics": ["max_magnitude"]},
    }
    with tempfile.TemporaryDirectory() as tmp, \
         patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}), \
         patch.object(DynamicCompilerEngine, "_ai_plan_open_request", return_value=mock_plan), \
         patch("core.ai_router.AIRouterClient.is_configured", return_value=False):
        flow = DynamicCompilerEngine().synthesize_flow(
            "Monitor live USGS earthquakes globally over the last 24 hours, filter events with magnitude >= 4.5, trigger an alert and dashboard"
        )
    data_node = next(n for n in flow["nodes"] if n["type"] == "data")
    assert data_node["data"]["config"]["bbox"] == ""
    assert data_node["data"]["config"]["collection"] == "all_day"
    alert_node = next(n for n in flow["nodes"] if n["type"] == "output" and n["data"]["config"].get("output_mode") == "alert")
    assert alert_node["data"]["config"]["threshold"] == 4.5
    assert alert_node["data"]["config"]["condition"] == "gte"


def test_autonomous_self_healer_repairs_root_cause_preserves_thresholds_and_prevents_loops():
    reset_healing_fingerprints("heal_proj")
    nodes = [
        {"id": "d1", "type": "data", "data": {"title": "USGS Feed", "config": {"adapter": "catalog", "source": "usgs_feeds", "collection": "all_day"}}},
        {"id": "p1", "type": "processing", "data": {"title": "Filter Quakes", "config": {"engine": "python", "scientific_mode": False, "code": "import numpy as np\ndef run(inputs, config, ctx):\n    return {'outputs': {'result': {'metrics': {'max_magnitude': 5.2}}}}\n"}}},
        {"id": "a1", "type": "alert", "data": {"title": "Quake Alert", "config": {"condition": "gte", "metric_key": "peak_mag", "threshold": 4.5}}},
    ]
    edges = [
        {"source": "d1", "target": "p1", "sourceHandle": "data", "targetHandle": "data"},
        {"source": "p1", "target": "a1", "sourceHandle": "result", "targetHandle": "data"},
    ]

    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": tmp}):
        client = TestClient(backend_server.app)
        # 1. Auto-fix missing scientific_mode for numpy import while preserving d1 and a1 untouched
        resp = client.post(
            "/api/pipeline/auto-fix",
            json={
                "project_id": "heal_proj",
                "nodes": nodes,
                "edges": edges,
                "failed_jobs": [{"node_id": "p1", "error": "ModuleNotFoundError: No module named 'numpy'"}],
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "fixed"
        assert body["can_retry"] is True
        repaired_p1 = next(n for n in body["nodes"] if n["id"] == "p1")
        assert repaired_p1["data"]["config"]["scientific_mode"] is True
        repaired_a1 = next(n for n in body["nodes"] if n["id"] == "a1")
        assert repaired_a1["data"]["config"]["threshold"] == 4.5

        # 2. Align alert metric_key from observed upstream metrics WITHOUT changing threshold 4.5 or condition 'gte'
        healer = AutonomousSelfHealer()
        res2 = healer.diagnose_and_repair(
            project_id="heal_proj",
            nodes=body["nodes"],
            edges=edges,
            failed_jobs=[{"node_id": "a1", "error": "Alert metric 'peak_mag' is missing from the upstream result."}],
            inline_results={"p1": {"metrics": {"max_magnitude": 5.2}}},
        )
        assert res2["status"] == "fixed"
        fixed_a1 = next(n for n in res2["nodes"] if n["id"] == "a1")
        assert fixed_a1["data"]["config"]["metric_key"] == "max_magnitude"
        assert fixed_a1["data"]["config"]["threshold"] == 4.5
        assert fixed_a1["data"]["config"]["condition"] == "gte"

        # 3. Verify immutable requirement guard rejects any candidate that alters a user-defined threshold
        imm = _extract_immutable_requirements(res2["nodes"])
        tampered = [dict(n) for n in res2["nodes"]]
        tampered[2] = {"id": "a1", "type": "alert", "data": {"config": {"condition": "gte", "metric_key": "max_magnitude", "threshold": 1.0}}}
        violation = _verify_immutable_requirements(imm, tampered)
        assert violation is not None and "threshold" in violation.lower()


def test_unified_chat_answers_questions_on_empty_canvas_without_manual_mode():
    client = TestClient(backend_server.app)
    with patch.object(backend_server.openrouter, "is_configured", return_value=True), \
         patch.object(
             backend_server.openrouter,
             "chat_completion",
             side_effect=[
                 '{"intent": "question", "confidence": 0.96, "reason": "conceptual question"}',
                 "NDVI is (NIR - Red) / (NIR + Red), measuring live green vegetation density.",
             ],
         ):
        resp = client.post("/api/chat/message", json={"message": "What is NDVI in remote sensing?", "web_search": False})
        assert resp.status_code == 200
        data = resp.json()
        assert data["action"] in {"reply", "chat"}
        assert "NDVI" in data["reply"]
        assert not data.get("flow")
