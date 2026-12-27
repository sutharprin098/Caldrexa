# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Unified Antigravity-style Autonomous Geospatial Agent Engine.

Combines:
- Dynamic multilingual intent understanding & reasoning (zero keyword routers)
- Structured task planning
- Observe-Think-Act tool-calling loop with repetition/budget guards
- STAC/COG streaming discovery & isolated scientific Python execution
- Lovable-style surgical workflow/dashboard editing with version snapshots
- VeriGeo scientific runtime verification + Tier-1/Tier-2 repair-retest
- Playwright headless Chromium dashboard verification
- Persistent FTS5 semantic & episodic memory
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Callable, Dict, List, Optional

from core.agent_tools import AgentToolRegistry
from core.ai_router import AIRouterClient
from core.memory_store import MemoryStore

ProgressCallback = Optional[Callable[[Dict[str, Any]], None]]


class AutonomousGeospatialEngine:
    """Task-oriented autonomous geospatial development & execution orchestrator."""

    def __init__(
        self,
        ai_client: Optional[AIRouterClient] = None,
        memory_store: Optional[MemoryStore] = None,
    ):
        self.ai = ai_client or AIRouterClient()
        self.memory = memory_store or MemoryStore()

    def run_task(
        self,
        project_id: str,
        user_prompt: str,
        history: Optional[List[Dict[str, Any]]] = None,
        max_steps: int = 12,
        progress_cb: ProgressCallback = None,
        tools: Optional[AgentToolRegistry] = None,
        model: Optional[str] = None,
    ) -> Dict[str, Any]:
        started = time.monotonic()
        registry = tools or AgentToolRegistry(project_id=project_id)
        trace: List[Dict[str, Any]] = []
        seen_calls: set[str] = set()

        def _emit(event: Dict[str, Any]) -> None:
            trace.append({**event, "timestamp": time.strftime("%H:%M:%S")})
            if callable(progress_cb):
                try:
                    progress_cb(event)
                except Exception:
                    pass

        if not self.ai.is_configured():
            return {
                "status": "blocked",
                "reply": "No AI provider is configured. Configure an API key (e.g., OpenRouter, FreeLLMAPI, OpenAI, Anthropic, Gemini, or Ollama) to run autonomous tasks.",
                "trace": trace,
                "elapsed_seconds": round(time.monotonic() - started, 3),
            }

        mem_ctx = self.memory.build_system_context(project_id=project_id, query=user_prompt)
        lessons = self.memory.recall_lessons(user_prompt, limit=3, project_id=project_id)
        lesson_ctx = ""
        if lessons:
            lesson_ctx = "VERIFIED PAST REPAIR LESSONS:\n" + "\n".join(
                f"- {l['error_signature']} -> {l['resolution']}" for l in lessons
            )

        sys_prompt = (
            "You are Caldrexa Autonomous Geospatial Agent.\n"
            "Rules:\n"
            "1. Never invent data, coordinates, citations, or fake metrics.\n"
            "2. For any geospatial task, discover real datasets/APIs/files FIRST, then inspect schemas/CRS/bands.\n"
            "3. Prefer AOI-windowed COG reads (fetch_cog_window) over full-scene downloads.\n"
            "4. Preserve unaffected workflow nodes and dashboard components by using patch_workflow.\n"
            "5. Verify spatial outputs with VeriGeo (verify_scientific_artifact or execute_workflow with verify_verigeo=true) and fix defects before finishing.\n"
            "6. If essential user information (such as target region, dataset, or threshold) is genuinely missing and cannot be discovered, return status='needs_clarification' with concise targeted questions.\n"
            "7. Respond naturally in the user's language (supports English, Hindi, Hinglish, Spanish, French, etc.).\n"
            + (f"\n{mem_ctx}\n" if mem_ctx else "")
            + (f"\n{lesson_ctx}\n" if lesson_ctx else "")
        )

        messages: List[Dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
        for turn in (history or [])[-8:]:
            if isinstance(turn, dict) and turn.get("content"):
                messages.append({"role": str(turn.get("role", "user")), "content": str(turn["content"])[:1500]})
        messages.append({"role": "user", "content": user_prompt})

        _emit({"step": "plan", "status": "running", "message": "Analyzing intent and planning autonomous steps..."})

        final_result: Optional[Dict[str, Any]] = None
        tool_steps = 0
        for step_idx in range(1, max(1, min(int(max_steps), 30)) + 1):
            decision = self.ai.chat_with_tools(messages, registry.list_specs(), model=model, temperature=0.1)
            action = decision.get("action")
            thought = decision.get("thought") or ""

            if action != "tool_call":
                _emit({"step": f"step_{step_idx}", "status": "completed", "message": decision.get("summary") or "Completed autonomous task."})
                final_result = {
                    "status": decision.get("status") or "completed",
                    "reply": decision.get("reply") or "",
                    "summary": decision.get("summary") or "",
                    "thought": thought,
                }
                break

            tool_name = str(decision.get("tool") or "")
            tool_args = decision.get("args") if isinstance(decision.get("args"), dict) else {}
            sig = hashlib.sha256(f"{tool_name}:{json.dumps(tool_args, sort_keys=True, default=str)}".encode()).hexdigest()[:16]
            if sig in seen_calls:
                _emit({"step": f"tool_{step_idx}", "status": "stopped", "tool": tool_name, "message": "Repeated identical tool call detected; halting loop."})
                messages.append({"role": "assistant", "content": json.dumps({"action": "tool_call", "tool": tool_name, "args": tool_args})})
                messages.append({"role": "user", "content": f"SYSTEM: You already executed identical tool call {tool_name}({json.dumps(tool_args, default=str)[:200]}). Either proceed with a different action or emit action='final'."})
                continue
            seen_calls.add(sig)

            _emit({"step": f"tool_{step_idx}", "status": "running", "tool": tool_name, "thought": thought, "message": f"Running {tool_name}..."})
            tool_steps += 1
            tool_out = registry.execute(tool_name, tool_args)
            ok = bool(tool_out.get("ok"))
            _emit({"step": f"tool_{step_idx}", "status": "completed" if ok else "failed", "tool": tool_name, "message": f"{tool_name} -> {'ok' if ok else tool_out.get('error', 'failed')}"})

            # Truncate huge payloads in LLM observation window while preserving structure.
            obs_str = json.dumps(tool_out, default=str)
            if len(obs_str) > 6000:
                obs_str = obs_str[:6000] + "... [truncated]"
            messages.append({"role": "assistant", "content": json.dumps({"thought": thought, "action": "tool_call", "tool": tool_name, "args": tool_args})})
            messages.append({"role": "user", "content": f"TOOL_RESULT ({tool_name}): {obs_str}"})

        if final_result is None:
            final_result = {
                "status": "max_steps_reached",
                "reply": f"Autonomous agent reached the step limit ({max_steps}) after running {len(trace)} actions.",
                "summary": "Step limit reached.",
            }

        self.memory.append_chat("user", user_prompt, project_id=project_id)
        self.memory.append_chat("assistant", final_result.get("reply", ""), project_id=project_id)

        return {
            **final_result,
            "project_id": project_id,
            "steps_taken": tool_steps,
            "trace": trace,
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
