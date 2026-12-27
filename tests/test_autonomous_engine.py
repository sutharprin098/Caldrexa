# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Tests for AutonomousGeospatialEngine, AgentToolRegistry security, and FTS5 MemoryStore."""
from __future__ import annotations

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


def test_tool_registry_blocks_traversal_and_secrets():
    reg = AgentToolRegistry(project_id="sec_test")
    r_trav = reg.execute("read_workspace_file", {"path": "../../../.env"})
    assert not r_trav["ok"]
    r_sec = reg.execute("read_workspace_file", {"path": ".env"})
    assert not r_sec["ok"]


def test_memory_store_fts_and_episodic_lessons(tmp_path):
    mem = MemoryStore(db_path=str(tmp_path / "mem.db"))
    mem.add_memory("User prefers COG windowed reads with Sentinel-2 L2A", category="preference", project_id="p1")
    mem.add_memory("Target CRS for Uttarakhand projects is EPSG:32644", category="fact", project_id="p1")
    hits = mem.search_memories("Sentinel COG", project_id="p1")
    assert hits and "COG" in hits[0]["content"]

    mem.add_lesson("uint8 NDVI truncation", "Cast bands to float32 before computing normalized difference", project_id="p1")
    lessons = mem.recall_lessons("NDVI truncation", project_id="p1")
    assert lessons and "float32" in lessons[0]["resolution"]
