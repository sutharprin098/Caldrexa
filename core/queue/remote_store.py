# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Small Redis/Render Key Value queue used by the separated cloud worker."""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any, Dict, List, Optional


class RemoteQueue:
    queue_key = "caldrexa:pipeline:queue"
    run_prefix = "caldrexa:pipeline:run:"
    project_prefix = "caldrexa:pipeline:project:"

    def __init__(self, url: str):
        try:
            import redis
        except ImportError as exc:  # pragma: no cover - exercised only in cloud image
            raise RuntimeError("The redis package is required when CALDREXA_QUEUE_URL is configured") from exc
        self.redis = redis.Redis.from_url(url, decode_responses=True, socket_timeout=10)

    @classmethod
    def from_environment(cls) -> Optional["RemoteQueue"]:
        url = (os.environ.get("CALDREXA_QUEUE_URL") or os.environ.get("REDIS_URL") or "").strip()
        if not url:
            return None
        return cls(url)

    def _key(self, run_id: str) -> str:
        return f"{self.run_prefix}{run_id}"

    def _project_key(self, project_id: str) -> str:
        return f"{self.project_prefix}{project_id}:latest"

    def enqueue_pipeline(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], context: Optional[Dict[str, Any]] = None) -> str:
        from core.secrets_vault import protect_workflow_secrets
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        nodes = protect_workflow_secrets({"nodes": nodes}).get("nodes", [])
        run_context = dict(context or {})
        project_id = str(run_context.get("project_id") or "").strip()
        payload = {"run_id": run_id, "nodes": nodes, "edges": edges, "context": run_context}
        self.redis.hset(self._key(run_id), mapping={
            "payload": json.dumps(payload),
            "status": "queued",
            "created_at": str(time.time()),
            "project_id": project_id,
        })
        if project_id:
            self.redis.set(self._project_key(project_id), run_id)
        self.redis.rpush(self.queue_key, run_id)
        return run_id

    def get_latest_run_for_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        run_id = self.redis.get(self._project_key(str(project_id)))
        return self.get_run_status(str(run_id)) if run_id else None

    def get_run_status(self, run_id: str) -> Optional[Dict[str, Any]]:
        raw = self.redis.hget(self._key(run_id), "status_json")
        if raw:
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                pass
        if not self.redis.exists(self._key(run_id)):
            return None
        return {"run_id": run_id, "status": self.redis.hget(self._key(run_id), "status") or "queued", "jobs": []}

    def get_run_context(self, run_id: str) -> Dict[str, Any]:
        raw = self.redis.hget(self._key(run_id), "payload")
        if not raw:
            return {}
        try:
            payload = json.loads(raw)
            context = payload.get("context") if isinstance(payload, dict) else None
            return context if isinstance(context, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}

    def update_run_context(self, run_id: str, context: Dict[str, Any]) -> bool:
        """Persist worker-refreshed context; gateway sessions are ciphertext only."""
        key = self._key(run_id)
        raw = self.redis.hget(key, "payload")
        if not raw:
            return False
        payload = json.loads(raw)
        payload["context"] = context if isinstance(context, dict) else {}
        self.redis.hset(key, mapping={"payload": json.dumps(payload, ensure_ascii=False)})
        return True

    def cancel_run(self, run_id: str) -> bool:
        if not self.redis.exists(self._key(run_id)):
            return False
        self.redis.hset(self._key(run_id), mapping={"cancelled": "1", "status": "cancelled"})
        return True

    def retry_from_node(self, run_id: str, node_id: str) -> bool:
        key = self._key(run_id)
        payload = self.redis.hget(key, "payload")
        if not payload:
            return False
        self.redis.hset(key, mapping={"cancelled": "0", "status": "queued", "retry_node_id": node_id})
        self.redis.rpush(self.queue_key, run_id)
        return True

    def claim(self, timeout: int = 5) -> Optional[Dict[str, Any]]:
        item = self.redis.blpop(self.queue_key, timeout=timeout)
        if not item:
            return None
        run_id = item[1]
        raw = self.redis.hget(self._key(run_id), "payload")
        if not raw:
            return None
        self.redis.hset(self._key(run_id), "status", "running")
        return json.loads(raw)

    def is_cancelled(self, run_id: str) -> bool:
        return self.redis.hget(self._key(run_id), "cancelled") == "1"

    def update_status(self, run_id: str, status: Dict[str, Any]) -> None:
        self.redis.hset(self._key(run_id), mapping={
            "status": str(status.get("status") or "running"),
            "status_json": json.dumps(status, ensure_ascii=False),
        })

