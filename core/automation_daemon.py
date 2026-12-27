# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Project-aware workflow scheduler and automation daemon.

Schedules active workflows and project TriggerNode cron/interval triggers
through Caldrexa's durable execution store / pipeline executor with atomic
locked state persistence and zero hardcoded domain telemetry.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional

from core.pipeline_engine import CaldrexaPipelineExecutor

base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(base_dir, "data", "dashboard_state.json")
ACTIVE_FLOW_FILE = os.path.join(base_dir, "data", "active_flow.json")


def _cron_field_matches(expr: str, value: int, min_val: int, max_val: int) -> bool:
    expr = expr.strip()
    if expr == "*":
        return True
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        if part.startswith("*/"):
            try:
                step = int(part[2:])
                if step > 0 and (value - min_val) % step == 0:
                    return True
            except ValueError:
                return False
        elif "-" in part:
            try:
                lo, hi = (int(x) for x in part.split("-", 1))
                if lo <= value <= hi:
                    return True
            except ValueError:
                return False
        else:
            try:
                if int(part) == value:
                    return True
            except ValueError:
                return False
    return False


def cron_matches(cron_expr: str, when: Optional[dt.datetime] = None) -> bool:
    """Lightweight 5-field cron matcher: minute hour day-of-month month day-of-week."""
    fields = (cron_expr or "").strip().split()
    if len(fields) != 5:
        return False
    now = when or dt.datetime.utcnow()
    # Python weekday(): Mon=0..Sun=6; cron: Sun=0..Sat=6
    cron_dow = (now.weekday() + 1) % 7
    return (
        _cron_field_matches(fields[0], now.minute, 0, 59)
        and _cron_field_matches(fields[1], now.hour, 0, 23)
        and _cron_field_matches(fields[2], now.day, 1, 31)
        and _cron_field_matches(fields[3], now.month, 1, 12)
        and _cron_field_matches(fields[4], cron_dow, 0, 6)
    )


def _atomic_write_json(path: str, payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, default=str)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


class CaldrexaAutomationDaemon:
    _instance = None
    _init_lock = threading.Lock()

    def __new__(cls):
        with cls._init_lock:
            if cls._instance is None:
                inst = super(CaldrexaAutomationDaemon, cls).__new__(cls)
                inst.is_running = False
                inst.worker_thread = None
                inst.interval_seconds = 15
                inst.execution_count = 0
                inst.last_run_timestamp = None
                inst._state_lock = threading.Lock()
                inst._last_cron_minute: Dict[str, str] = {}
                inst.pipeline_executor = CaldrexaPipelineExecutor()
                cls._instance = inst
        return cls._instance

    def get_dashboard_state(self) -> Dict[str, Any]:
        with self._state_lock:
            if os.path.exists(STATE_FILE):
                try:
                    with open(STATE_FILE, "r", encoding="utf-8") as f:
                        return json.load(f)
                except (OSError, json.JSONDecodeError):
                    pass
            return self._create_initial_state()

    def _create_initial_state(self) -> Dict[str, Any]:
        return {
            "system_status": "standby",
            "runs_completed": 0,
            "recent_runs": [],
            "event_feed": [],
            "last_updated": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
        }

    def save_dashboard_state(self, state: Dict[str, Any]) -> None:
        with self._state_lock:
            state["last_updated"] = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
            _atomic_write_json(STATE_FILE, state)

    def trigger_run_now(
        self,
        source_label: Optional[str] = None,
        flow_override: Optional[Dict[str, Any]] = None,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        source = source_label or (f"project:{project_id}" if project_id else "active_workflow")
        now_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        flow_data = flow_override
        if flow_data is None and os.path.exists(ACTIVE_FLOW_FILE):
            try:
                with open(ACTIVE_FLOW_FILE, "r", encoding="utf-8") as f:
                    flow_data = (json.load(f) or {}).get("flow")
            except (OSError, json.JSONDecodeError):
                flow_data = None

        if not flow_data or not flow_data.get("nodes"):
            return {"status": "error", "error": "No active workflow is configured; nothing was executed."}

        execution_result = self.pipeline_executor.execute_graph(
            nodes=flow_data["nodes"],
            edges=flow_data.get("edges", []),
            project_id=project_id,
        )
        run_status = execution_result.get("status", "failed")
        self.execution_count += 1

        state = self.get_dashboard_state()
        state["system_status"] = "active" if run_status == "success" else "degraded"
        state["runs_completed"] = int(state.get("runs_completed") or 0) + (1 if run_status == "success" else 0)
        run_entry = {
            "run_seq": self.execution_count,
            "source": source,
            "project_id": project_id,
            "timestamp": now_str,
            "status": run_status,
            "execution_time_seconds": execution_result.get("execution_time_seconds"),
        }
        recent: List[Dict[str, Any]] = list(state.get("recent_runs") or [])
        recent.insert(0, run_entry)
        state["recent_runs"] = recent[:25]

        events: List[Dict[str, Any]] = list(state.get("event_feed") or [])
        events.insert(0, {"timestamp": now_str, "source": source, "event": f"Workflow executed: status={run_status}"})
        state["event_feed"] = events[:50]

        self.last_run_timestamp = now_str
        self.save_dashboard_state(state)

        return {
            "status": run_status,
            "execution_count": self.execution_count,
            "timestamp": now_str,
            "source": source,
            "pipeline_summary": execution_result.get("summary") if execution_result else None,
        }

    def check_project_schedules(self, now: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
        """Evaluate project TriggerNode cron expressions and run due workflows once per minute."""
        from core.project_store import list_projects, load_project_flow

        when = now or dt.datetime.utcnow()
        minute_key = when.strftime("%Y-%m-%d %H:%M")
        triggered: List[Dict[str, Any]] = []
        for proj in list_projects():
            pid = proj.get("project_id") or proj.get("id")
            if not pid:
                continue
            flow = load_project_flow(pid) or {}
            for node in flow.get("nodes") or []:
                if node.get("type") != "trigger":
                    continue
                cfg = (node.get("data") or {}).get("config") or {}
                cron_expr = str(cfg.get("cron") or "").strip()
                if not cron_expr or not cron_matches(cron_expr, when):
                    continue
                dedupe_key = f"{pid}:{node.get('id')}"
                if self._last_cron_minute.get(dedupe_key) == minute_key:
                    continue
                self._last_cron_minute[dedupe_key] = minute_key
                triggered.append(self.trigger_run_now(source_label=f"cron:{pid}", flow_override=flow, project_id=pid))
        return triggered

    def _daemon_loop(self) -> None:
        while self.is_running:
            time.sleep(self.interval_seconds)
            if not self.is_running:
                break
            try:
                self.check_project_schedules()
            except Exception as exc:
                print(f"[Caldrexa Daemon Error] {exc}")

    def start_daemon(self, interval_seconds: int = 20) -> Dict[str, Any]:
        if self.is_running:
            return {"status": "already_running", "interval_seconds": self.interval_seconds}
        self.interval_seconds = max(5, int(interval_seconds))
        self.is_running = True
        self.worker_thread = threading.Thread(target=self._daemon_loop, daemon=True)
        self.worker_thread.start()
        state = self.get_dashboard_state()
        state["system_status"] = "scheduled"
        self.save_dashboard_state(state)
        return {"status": "started", "interval_seconds": self.interval_seconds}

    def stop_daemon(self) -> Dict[str, Any]:
        self.is_running = False
        state = self.get_dashboard_state()
        state["system_status"] = "standby"
        self.save_dashboard_state(state)
        return {"status": "stopped"}
