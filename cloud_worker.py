# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Render Background Worker entry point for cloud pipeline execution."""

from __future__ import annotations

import os
import time

from core.nodes.base import NodeRegistry
from core.queue import JobStore
from core.queue.remote_store import RemoteQueue
from core.queue.worker import CaldrexaWorker


def main() -> None:
    queue = RemoteQueue.from_environment()
    if queue is None:
        raise RuntimeError("CALDREXA_QUEUE_URL must point to the Render Key Value queue")
    NodeRegistry.load_builtins()
    local_store = JobStore(os.environ.get("CALDREXA_JOB_DB_PATH", "/app/data/caldrexa_worker_jobs.db"))
    executor = CaldrexaWorker(store=local_store, worker_tags=["*"])
    print("Caldrexa GIS worker connected to the shared cloud queue", flush=True)
    while True:
        payload = queue.claim(timeout=5)
        if not payload:
            continue
        remote_run_id = str(payload["run_id"])
        if queue.is_cancelled(remote_run_id):
            queue.update_status(remote_run_id, {"run_id": remote_run_id, "status": "cancelled", "jobs": []})
            continue
        try:
            local_run_id = local_store.enqueue_pipeline(payload.get("nodes") or [], payload.get("edges") or [], payload.get("context") or {})
            while True:
                if queue.is_cancelled(remote_run_id):
                    local_store.cancel_run(local_run_id)
                executor.run_once()
                local_context = local_store.get_run_context(local_run_id)
                if local_context.get("gateway_session"):
                    queue.update_run_context(remote_run_id, local_context)
                status = local_store.get_run_status(local_run_id)
                if status is None:
                    raise RuntimeError("Worker could not read its local pipeline status")
                status["run_id"] = remote_run_id
                if status.get("status") in {"success", "completed", "failed", "cancelled"}:
                    # The worker filesystem is private to this Render
                    # service. Publish real GeoTIFFs and the dashboard snapshot
                    # before telling the web service that the run is complete.
                    # A publish failure is surfaced as a failed run rather than
                    # exposing a dashboard containing dead worker paths.
                    try:
                        from core.cloud_artifacts import publish_run_status
                        status = publish_run_status(status, str(payload.get("context", {}).get("project_id") or ""), remote_run_id)
                    except Exception as exc:
                        status = {
                            "run_id": remote_run_id,
                            "status": "failed",
                            "jobs": status.get("jobs", []),
                            "error": f"Cloud artifact publication failed: {exc}",
                        }
                queue.update_status(remote_run_id, status)
                if status.get("status") in {"success", "failed", "cancelled", "completed"}:
                    break
                time.sleep(0.05)
        except Exception as exc:
            queue.update_status(remote_run_id, {"run_id": remote_run_id, "status": "failed", "jobs": [], "error": str(exc)})


if __name__ == "__main__":
    main()
