# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Tests for AutonomousGeospatialEngine, AgentToolRegistry security, and FTS5 MemoryStore."""
from __future__ import annotations

from unittest.mock import patch

from core.agent_tools import AgentToolRegistry
from core.autonomous_engine import AutonomousGeospatialEngine
from core.memory_store import MemoryStore


class _FakeAIClient:
    def __init__(self, decisions):
        self._decisions = list(decisions)

    def is_configured(self):
        return True

    def chat_with_tools(self, messages, tools, model=None, max_tokens=1800, temperature=0.1):
        return self._decisions.pop(0)


def test_autonomous_engine_tool_loop_and_repetition_guard(tmp_path):
    mem = MemoryStore(db_path=str(tmp_path / "mem.db"))
    ai = _FakeAIClient([
        {"thought": "Inspect catalog", "action": "tool_call", "tool": "list_node_catalog", "args": {}},
        {"thought": "Save preference", "action": "tool_call", "tool": "save_project_memory", "args": {"content": "Prefers EPSG:32643", "category": "preference"}},
        {"thought": "Done", "action": "final", "status": "completed", "reply": "All set.", "summary": "Completed"},
    ])
    eng = AutonomousGeospatialEngine(ai_client=ai, memory_store=mem)
    tools = AgentToolRegistry(project_id="auto_test")
    res = eng.run_task("auto_test", "Check available nodes", tools=tools, max_steps=6)
    assert res["status"] == "completed"
    assert res["steps_taken"] == 2
    assert res["reply"] == "All set."


def test_autonomous_engine_pauses_for_opaque_budget_approval(tmp_path):
    from core.budget_approval import pending_budget_approvals

    private_args = {"href": "https://provider.example/scene.tif?sig=private", "bbox": [1.0, 2.0, 3.0, 4.0]}
    ai = _FakeAIClient([{
        "action": "tool_call",
        "tool": "fetch_cog_window",
        "args": private_args,
    }])
    tools = AgentToolRegistry(project_id="budget_engine")
    tools._handlers["fetch_cog_window"] = lambda _args: {
        "ok": False,
        "needs_approval": True,
        "budget_details": {"budget": "pixel_count", "requested_pixels": 900, "limit_pixels": 500},
    }
    eng = AutonomousGeospatialEngine(ai_client=ai, memory_store=MemoryStore(db_path=str(tmp_path / "mem.db")))

    result = eng.run_task("budget_engine", "Read this COG", tools=tools)

    assert result["status"] == "needs_approval"
    assert result["pending_approval"]["budget_details"]["requested_pixels"] == 900
    assert "sig=private" not in str(result)
    pending = pending_budget_approvals.consume(result["pending_approval"]["approval_id"], "budget_engine")
    assert pending["tool_name"] == "fetch_cog_window"
    assert pending["tool_args"] == private_args


def test_tool_registry_blocks_traversal_and_secrets():
    reg = AgentToolRegistry(project_id="sec_test")
    r_trav = reg.execute("read_workspace_file", {"path": "../../../.env"})
    assert not r_trav["ok"]
    r_sec = reg.execute("read_workspace_file", {"path": ".env"})
    assert not r_sec["ok"]


def test_literature_retrieval_tool_exposes_bounded_text_and_provenance():
    reg = AgentToolRegistry(project_id="literature_tool_test")
    paper = {"title": "A verified paper", "doi": "10.1234/example", "is_open_access": True,
             "abstract_only": False, "full_text_url": "https://example.org/paper", "provider": "europe_pmc"}
    retrieval = {"status": "retrieved", "text": "x" * 2000, "source_url": paper["full_text_url"],
                 "license": "cc-by", "provider": "europe_pmc", "doi": paper["doi"], "truncated": False}
    with patch("core.scientific_literature.ScientificLiteratureEngine.retrieve_open_access_text", return_value=retrieval):
        result = reg.execute("retrieve_open_access_paper", {"paper": paper, "max_chars": 800})
    assert result["ok"]
    assert result["status"] == "retrieved"
    assert len(result["text"]) == 800
    assert result["truncated"]
    assert result["source_url"] == paper["full_text_url"]
    assert result["license"] == "cc-by"


def test_literature_retrieval_tool_rejects_non_paper_input():
    result = AgentToolRegistry(project_id="literature_tool_test").execute("retrieve_open_access_paper", {"paper": "10.1234/example"})
    assert result["ok"] is False
    assert result["status"] == "invalid_input"


def test_memory_store_fts_and_episodic_lessons(tmp_path):
    mem = MemoryStore(db_path=str(tmp_path / "mem.db"))
    mem.add_memory("User prefers COG windowed reads with Sentinel-2 L2A", category="preference", project_id="p1")
    mem.add_memory("Target CRS for Uttarakhand projects is EPSG:32644", category="fact", project_id="p1")
    hits = mem.search_memories("Sentinel COG", project_id="p1")
    assert hits and "COG" in hits[0]["content"]

    mem.add_lesson("uint8 NDVI truncation", "Cast bands to float32 before computing normalized difference", project_id="p1")
    lessons = mem.recall_lessons("NDVI truncation", project_id="p1")
    assert lessons and "float32" in lessons[0]["resolution"]
