# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Short-lived, one-use approval records for resource-budget overrides."""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Dict, Optional

from core.project_store import sanitize_project_id


class PendingBudgetApprovals:
    """Keep exact pending operations server-side until the user approves once."""

    def __init__(self, ttl_seconds: int = 600, max_pending: int = 1000):
        self.ttl_seconds = max(30, int(ttl_seconds))
        self.max_pending = max(10, int(max_pending))
        self._lock = threading.Lock()
        self._pending: Dict[str, Dict[str, Any]] = {}

    def create(self, project_id: str, tool_name: str, tool_args: Dict[str, Any], budget_details: Dict[str, Any]) -> str:
        token = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._pending = {key: item for key, item in self._pending.items() if item["expires_at"] > now}
            if len(self._pending) >= self.max_pending:
                oldest = min(self._pending, key=lambda key: self._pending[key]["created_at"])
                self._pending.pop(oldest, None)
            self._pending[token] = {
                "project_id": sanitize_project_id(project_id),
                "tool_name": str(tool_name),
                "tool_args": dict(tool_args),
                "budget_details": dict(budget_details),
                "created_at": now,
                "expires_at": now + self.ttl_seconds,
            }
        return token

    def consume(self, token: str, project_id: str) -> Optional[Dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            item = self._pending.get(str(token or ""))
            if not item:
                return None
            if item["expires_at"] <= now:
                self._pending.pop(str(token), None)
                return None
            if item["project_id"] != sanitize_project_id(project_id):
                return None
            return self._pending.pop(str(token))


pending_budget_approvals = PendingBudgetApprovals()
