# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import json
import time
import threading
from typing import Dict, Any, Optional

base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if base_dir not in sys.path:
    sys.path.append(base_dir)

from core.pipeline_engine import CaldrexaPipelineExecutor

STATE_FILE = os.path.join(base_dir, "data", "dashboard_state.json")
ACTIVE_FLOW_FILE = os.path.join(base_dir, "data", "active_flow.json")

class CaldrexaAutomationDaemon:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(CaldrexaAutomationDaemon, cls).__new__(cls)
            cls._instance.is_running = False
            cls._instance.worker_thread = None
            cls._instance.interval_seconds = 15
            cls._instance.execution_count = 0
            cls._instance.last_run_timestamp = None
            cls._instance.pipeline_executor = CaldrexaPipelineExecutor()
        return cls._instance

    def get_dashboard_state(self) -> Dict[str, Any]:
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return self._create_initial_state()

    def _create_initial_state(self) -> Dict[str, Any]:
        return {
            "system_status": "standby",
            "active_satellite_source": None,
            "kpis": {
                "hectares_monitored": None,
                "anomalies_detected": None,
                "satellite_passes_processed": 0,
                "active_alerts": 0
            },
            "recent_satellite_passes": [],
            "event_feed": [
                {"timestamp": time.strftime("%H:%M:%S"), "source": "System", "event": "Caldrexa Autonomous OS Initialized in Standby Mode"}
            ],
            "last_updated": time.strftime("%Y-%m-%d %H:%M:%S")
        }

    def save_dashboard_state(self, state: Dict[str, Any]):
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        state["last_updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2)

    def trigger_run_now(self, source_label: Optional[str] = None) -> Dict[str, Any]:
        source = source_label or "active workflow"
        now_str = time.strftime("%H:%M:%S")
        flow_data = None
        if os.path.exists(ACTIVE_FLOW_FILE):
            try:
                with open(ACTIVE_FLOW_FILE, "r", encoding="utf-8") as f:
                    flow_obj = json.load(f)
                    flow_data = flow_obj.get("flow")
            except Exception:
                pass
                
        if not flow_data or "nodes" not in flow_data or not flow_data.get("nodes"):
            return {"status": "error", "error": "No active workflow is configured; nothing was executed."}

        execution_result = self.pipeline_executor.execute_graph(
            nodes=flow_data["nodes"],
            edges=flow_data.get("edges", [])
        )
        if execution_result.get("status") != "success":
            return {
                "status": "failed",
                "timestamp": now_str,
                "source": source,
                "pipeline_summary": execution_result,
            }

        self.execution_count += 1

        state = self.get_dashboard_state()
        state["system_status"] = "active"
        state["kpis"]["satellite_passes_processed"] = self.execution_count
        
        new_pass = {
            "pass_id": f"PASS-{self.execution_count:04d}",
            "satellite": source,
            "timestamp": now_str,
            "status": "PROCESSED",
            "execution_time_seconds": execution_result.get("execution_time_seconds"),
        }
        state["recent_satellite_passes"].insert(0, new_pass)
        state["recent_satellite_passes"] = state["recent_satellite_passes"][:10]

        event_msg = f"Active workflow executed from {source}. Pipeline status: {execution_result.get('status')}."
        state["event_feed"].insert(0, {
            "timestamp": now_str,
            "source": source,
            "event": event_msg
        })
        state["event_feed"] = state["event_feed"][:25]

        self.last_run_timestamp = now_str
        self.save_dashboard_state(state)

        return {
            "status": "success",
            "execution_count": self.execution_count,
            "timestamp": now_str,
            "source": source,
            "pipeline_summary": execution_result.get("summary") if execution_result else "Autonomous DAG Executed"
        }

    def _daemon_loop(self):
        while self.is_running:
            time.sleep(self.interval_seconds)
            if not self.is_running:
                break
            try:
                self.trigger_run_now()
            except Exception as e:
                print(f"[Caldrexa Daemon Error] {str(e)}")

    def start_daemon(self, interval_seconds: int = 20):
        if self.is_running:
            return {"status": "already_running", "interval_seconds": self.interval_seconds}
        self.interval_seconds = interval_seconds
        self.is_running = True
        self.worker_thread = threading.Thread(target=self._daemon_loop, daemon=True)
        self.worker_thread.start()
        
        state = self.get_dashboard_state()
        state["system_status"] = "continuous_monitoring_24_7"
        self.save_dashboard_state(state)
        
        return {"status": "started", "interval_seconds": self.interval_seconds}

    def stop_daemon(self):
        self.is_running = False
        state = self.get_dashboard_state()
        state["system_status"] = "standby"
        self.save_dashboard_state(state)
        return {"status": "stopped"}

    def get_status(self):
        return {
            "is_running": self.is_running,
            "interval_seconds": self.interval_seconds,
            "execution_count": self.execution_count,
            "last_run_timestamp": self.last_run_timestamp
        }
