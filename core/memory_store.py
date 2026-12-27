# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

DEFAULT_MEMORY_DB = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "caldrexa_memory.db",
)


class MemoryStore:
    """Persistent Antigravity-style AI memory (facts, preferences, project context, chat history)."""

    def __init__(self, db_path: str = DEFAULT_MEMORY_DB):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL DEFAULT 'fact',
                    project_id TEXT,
                    content TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS chat_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )

    def add_memory(self, content: str, category: str = "fact", project_id: Optional[str] = None) -> int:
        content = content.strip()
        if not content:
            return 0
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT id FROM memories WHERE content = ?", (content,)).fetchone()
            if existing:
                return int(existing["id"])
            cur = conn.execute(
                "INSERT INTO memories (category, project_id, content, created_at) VALUES (?, ?, ?, ?)",
                (category, project_id, content, time.time()),
            )
            return int(cur.lastrowid)

    def list_memories(self, limit: int = 30, project_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if project_id:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE project_id IS NULL OR project_id = ? ORDER BY id DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def delete_memory(self, memory_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    def append_chat(self, role: str, content: str, project_id: Optional[str] = None) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO chat_history (project_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                (project_id, role, content, time.time()),
            )

    def get_chat_history(self, limit: int = 20, project_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if project_id:
                rows = conn.execute(
                    "SELECT role, content, project_id, created_at FROM chat_history WHERE project_id = ? ORDER BY id DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT role, content, project_id, created_at FROM chat_history ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def extract_and_save_from_prompt(self, prompt: str, project_id: Optional[str] = None) -> None:
        """Automatically remember key user preferences/locations/goals from prompts."""
        low = prompt.lower()
        for city in ("mumbai", "delhi", "pune", "assam", "bengaluru", "bangalore", "hyderabad", "chennai", "kolkata"):
            if city in low:
                self.add_memory(f"User frequently monitors location: {city.title()}", category="preference", project_id=project_id)
        if any(k in low for k in ("remember", "yaad rakhna", "save memory", "my name is", "mera naam")):
            self.add_memory(prompt.strip(), category="user_note", project_id=project_id)

    def build_system_context(self, project_id: Optional[str] = None) -> str:
        mems = self.list_memories(limit=15, project_id=project_id)
        if not mems:
            return ""
        lines = [f"- [{m['category']}] {m['content']}" for m in mems]
        return "PERSISTENT USER MEMORY (Remember these facts & preferences):\n" + "\n".join(lines)
