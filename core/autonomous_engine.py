# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Unified Autonomous AI Orchestration Engine for Caldrexa Studio.

Replaces separate Action, Agent, and Ask modes with one intelligent autonomous
orchestrator sharing a single project context across:
- Intent understanding (questions, workflow creation, surgical modification,
  execution, root-cause debugging/self-healing, custom node synthesis,
  dashboard editing, and publishing)
- Multi-step tool-calling geospatial agent loop (`AutonomousGeospatialEngine`)
- Data capability discovery (`DataSourceRegistry`, STAC/COG, API probing, GAS)
- Six Universal Core Nodes + Dynamic Custom Nodes
- VeriGeo scientific runtime verification & bounded `AutonomousSelfHealer`
- Persistent SQLite FTS5 memory & append-only revision history
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.agent_tools import AgentToolRegistry
from core.budget_approval import pending_budget_approvals
from core.ai_router import AIRouterClient
from core.memory_store import MemoryStore

logger = logging.getLogger(__name__)

ProgressCallback = Optional[Callable[[Dict[str, Any]], None]]
StepEmitter = Optional[Callable[[str, str, str, str], None]]


class AutonomousGeospatialEngine:
    """Observe-Think-Act autonomous tool-calling geospatial execution engine."""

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
                "reply": "No AI provider is configured. Configure an API key (OpenRouter, FreeLLMAPI, OpenAI, Anthropic, Gemini, or Ollama) to run autonomous tasks.",
                "trace": trace,
                "elapsed_seconds": round(time.monotonic() - started, 3),
            }

        hosted = any(
            os.environ.get(key, "").strip().lower() in {"1", "true", "yes", "on"}
            for key in ("RENDER", "VERCEL", "DYNO", "K_SERVICE", "WEBSITE_INSTANCE_ID", "CALDREXA_REMOTE_MODE")
        ) \
            or os.environ.get("CALDREXA_SITE_MODE", "").strip().lower() == "studio" \
            or os.environ.get("CALDREXA_WEB_ONLY", "").strip().lower() in {"1", "true", "yes", "on"}
        mem_ctx = self.memory.build_system_context(
            project_id=project_id, query=user_prompt, include_shared=not hosted
        )
        lessons = self.memory.recall_lessons(
            user_prompt, limit=3, project_id=project_id, include_shared=not hosted
        )
        lesson_ctx = ""
        if lessons:
            lesson_ctx = "VERIFIED PAST REPAIR LESSONS:\n" + "\n".join(
                f"- {l['error_signature']} -> {l['resolution']}" for l in lessons
            )

        sys_prompt = (
            "You are Caldrexa Unified Autonomous Geospatial Agent.\n"
            "Architecture: Caldrexa workflows use ONLY the 6 Universal Core Nodes (`trigger`, `data`, `processing`, `logic`, `storage`, `output`) plus any custom nodes (`create_custom_node`). Alerts are an Output mode.\n"
            "Rules:\n"
            "1. Never invent data, coordinates, citations, or fake metrics.\n"
            "2. Check `discover_data_capabilities` / `discover_stac_datasets` / `probe_api_endpoint` first. Global feeds (`spatial_mode='global_or_bbox'`) do NOT require a bbox.\n"
            "3. Prefer AOI-windowed COG reads (`fetch_cog_window`) over full-scene downloads.\n"
            "4. Preserve unaffected workflow nodes and user thresholds by using `patch_workflow` or `self_heal_workflow`.\n"
            "5. Verify spatial outputs with VeriGeo (`verify_scientific_artifact` or `execute_workflow` with `verify_verigeo=true`) and fix defects before finishing.\n"
            "6. If essential user information is genuinely missing and cannot be discovered, return `status='needs_clarification'` with concise targeted questions.\n"
            "7. Respond naturally in the user's language.\n"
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
            if tool_out.get("needs_approval") is True:
                if tool_name != "fetch_cog_window":
                    final_result = {
                        "status": "blocked",
                        "reply": "This operation exceeded a resource budget, but its tool has no trusted approval handler.",
                        "summary": "Resource budget approval is unavailable for this tool.",
                    }
                    _emit({"step": f"tool_{step_idx}", "status": "failed", "tool": tool_name, "message": final_result["reply"]})
                    break
                approval_id = pending_budget_approvals.create(
                    project_id=project_id,
                    tool_name=tool_name,
                    tool_args=tool_args,
                    budget_details=tool_out.get("budget_details") if isinstance(tool_out.get("budget_details"), dict) else {},
                )
                details = tool_out.get("budget_details") if isinstance(tool_out.get("budget_details"), dict) else {}
                final_result = {
                    "status": "needs_approval",
                    "reply": "This COG read exceeds a configured resource budget. Approve this exact request once, or reduce its area or resolution.",
                    "summary": "Waiting for user resource-budget approval.",
                    "pending_approval": {"approval_id": approval_id, "budget_details": details},
                }
                _emit({"step": f"tool_{step_idx}", "status": "approval_required", "tool": tool_name, "message": final_result["reply"]})
                break
            ok = bool(tool_out.get("ok"))
            _emit({"step": f"tool_{step_idx}", "status": "completed" if ok else "failed", "tool": tool_name, "message": f"{tool_name} -> {'ok' if ok else tool_out.get('error', 'failed')}"})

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


class UnifiedAutonomousOrchestrator:
    """Single intelligent chat & agent coordinator for Caldrexa Studio.

    Eliminates separate Action / Agent / Ask modes. Understands whether the user
    is asking a question, building a workflow, editing an existing graph or
    dashboard, executing, debugging/repairing a failure, or defining a custom
    node, and coordinates all internal engines under one shared project state.
    """

    def __init__(
        self,
        ai_client: AIRouterClient,
        compiler: Any,
        pipeline_executor: Any,
        execution_store: Any,
        memory_store: MemoryStore,
    ):
        self.ai = ai_client
        self.compiler = compiler
        self.executor = pipeline_executor
        self.store = execution_store
        self.memory = memory_store
        self.agent_loop = AutonomousGeospatialEngine(ai_client=ai_client, memory_store=memory_store)

    def _recent_failed_jobs(self, project_id: Optional[str]) -> Tuple[Optional[str], List[Dict[str, Any]]]:
        """Inspect JobStore for any failed jobs on the active project's latest run."""
        if not project_id or self.store is None:
            return None, []
        try:
            with self.store._connect() as conn:
                rows = conn.execute(
                    "SELECT run_id, status, context_json FROM pipeline_runs ORDER BY created_at DESC LIMIT 15"
                ).fetchall()
            for r in rows:
                try:
                    ctx = json.loads(r["context_json"] or "{}")
                except Exception:
                    ctx = {}
                if str(ctx.get("project_id") or "") == str(project_id):
                    if r["status"] == "failed":
                        run_state = self.store.get_run_status(r["run_id"]) or {}
                        failed = [
                            {
                                "node_id": j.get("node_id"),
                                "node_type": j.get("node_type"),
                                "title": j.get("node_title"),
                                "error": j.get("error"),
                                "logs": j.get("logs") or [],
                            }
                            for j in (run_state.get("jobs") or [])
                            if j.get("status") == "failed"
                        ]
                        return r["run_id"], failed
                    break
        except Exception:
            pass
        return None, []

    def synthesize_custom_node_from_prompt(self, prompt: str, model: Optional[str] = None) -> Dict[str, Any]:
        """Use the configured LLM (or safe deterministic structure) to create & register a reusable custom node."""
        from core.nodes.custom_registry import DEFAULT_CUSTOM_NODE_CODE, sanitize_custom_node_type, upsert_custom_node
        from core.structured_ai import parse_json_document

        spec: Dict[str, Any] = {}
        if self.ai.is_configured():
            sys_p = (
                "Design a reusable Caldrexa Custom Node from the user's request. Return ONLY JSON:\n"
                '{"node_type":"custom_<slug>","title":"Short Title","description":"1-sentence purpose",'
                '"scientific_mode":true,"config_schema":[{"name":"param","label":"Param","field_type":"number|text|select","default":0}],'
                '"code":"def run(inputs, config, ctx):\\n    ...\\n    return {\'outputs\': {\'result\': ...}, \'metrics\': {...}, \'summary\': \'...\'}"}\n'
                "Rules: Use real mathematical/geospatial logic in `code`, never fake coordinates or dummy metrics."
            )
            try:
                raw = self.ai.chat_completion(
                    [{"role": "system", "content": sys_p}, {"role": "user", "content": prompt}],
                    model=model,
                    max_tokens=1600,
                    temperature=0.1,
                )
                parsed = parse_json_document(raw)
                if isinstance(parsed, dict):
                    spec = parsed
            except Exception as exc:
                logger.warning("AI custom node synthesis fallback: %s", exc)

        words = [w for w in re.findall(r"[A-Za-z0-9]+", prompt) if w.lower() not in {"create", "build", "make", "a", "an", "the", "custom", "node", "for", "to"}][:4]
        fallback_slug = "_".join(w.lower() for w in words) or "processor"
        spec.setdefault("node_type", sanitize_custom_node_type(f"custom_{fallback_slug}"))
        spec.setdefault("title", " ".join(w.title() for w in words) or "Custom Processor")
        spec.setdefault("description", prompt[:200])
        spec.setdefault("code", DEFAULT_CUSTOM_NODE_CODE)
        spec["created_by"] = "autonomous_ai"
        return upsert_custom_node(spec)
