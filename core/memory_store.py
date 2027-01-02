# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Persistent semantic & episodic memory store backed by SQLite + FTS5."""
from __future__ import annotations

import os
import re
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
    """Persistent AI memory (facts, preferences, episodic repair lessons, chat history)."""

    def __init__(self, db_path: str = DEFAULT_MEMORY_DB):
        self.db_path = db_path
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._lock = threading.Lock()
        self._fts_enabled = False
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
                    rev_id TEXT,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS episodic_lessons (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id TEXT,
                    error_signature TEXT NOT NULL,
                    resolution TEXT NOT NULL,
                    domain TEXT,
                    verified INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                """
            )
            # Migrate older chat_history tables missing rev_id.
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(chat_history)").fetchall()}
            if "rev_id" not in cols:
                conn.execute("ALTER TABLE chat_history ADD COLUMN rev_id TEXT;")
            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
                    USING fts5(content, category, project_id, content='memories', content_rowid='id');
                    """
                )
                conn.executescript(
                    """
                    CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                        INSERT INTO memories_fts(rowid, content, category, project_id)
                        VALUES (new.id, new.content, new.category, COALESCE(new.project_id, ''));
                    END;
                    CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                        INSERT INTO memories_fts(memories_fts, rowid, content, category, project_id)
                        VALUES ('delete', old.id, old.content, old.category, COALESCE(old.project_id, ''));
                    END;
                    """
                )
                self._fts_enabled = True
            except sqlite3.OperationalError:
                self._fts_enabled = False

    def add_memory(self, content: str, category: str = "fact", project_id: Optional[str] = None) -> int:
        content = (content or "").strip()
        if not content:
            return 0
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM memories WHERE content = ? AND COALESCE(project_id, '') = COALESCE(?, '')",
                (content, project_id),
            ).fetchone()
            if existing:
                return int(existing["id"])
            cur = conn.execute(
                "INSERT INTO memories (category, project_id, content, created_at) VALUES (?, ?, ?, ?)",
                (category, project_id, content, time.time()),
            )
            return int(cur.lastrowid)

    def search_memories(
        self,
        query: str,
        limit: int = 10,
        project_id: Optional[str] = None,
        include_shared: bool = True,
    ) -> List[Dict[str, Any]]:
        """Semantic/keyword recall via SQLite FTS5 with safe LIKE fallback."""
        tokens = [t for t in re.findall(r"[\w]{2,}", query or "") if len(t) <= 64][:12]
        if not tokens:
            return self.list_memories(limit=limit, project_id=project_id, include_shared=include_shared)
        with self._lock, self._connect() as conn:
            if self._fts_enabled:
                fts_query = " OR ".join(f'"{t}"' for t in tokens)
                try:
                    if project_id and include_shared:
                        rows = conn.execute(
                            """
                            SELECT m.* FROM memories_fts f
                            JOIN memories m ON m.id = f.rowid
                            WHERE memories_fts MATCH ?
                              AND (m.project_id IS NULL OR m.project_id = ?)
                            ORDER BY rank LIMIT ?
                            """,
                            (fts_query, project_id, limit),
                        ).fetchall()
                    elif project_id:
                        rows = conn.execute(
                            """
                            SELECT m.* FROM memories_fts f
                            JOIN memories m ON m.id = f.rowid
                            WHERE memories_fts MATCH ? AND m.project_id = ?
                            ORDER BY rank LIMIT ?
                            """,
                            (fts_query, project_id, limit),
                        ).fetchall()
                    elif not include_shared:
                        return []
                    else:
                        rows = conn.execute(
                            """
                            SELECT m.* FROM memories_fts f
                            JOIN memories m ON m.id = f.rowid
                            WHERE memories_fts MATCH ?
                            ORDER BY rank LIMIT ?
                            """,
                            (fts_query, limit),
                        ).fetchall()
                    if rows:
                        return [dict(r) for r in rows]
                except sqlite3.OperationalError:
                    pass
            like_clauses = " OR ".join("content LIKE ?" for _ in tokens)
            params: List[Any] = [f"%{t}%" for t in tokens]
            if project_id and include_shared:
                sql = f"SELECT * FROM memories WHERE ({like_clauses}) AND (project_id IS NULL OR project_id = ?) ORDER BY id DESC LIMIT ?"
                params.extend([project_id, limit])
            elif project_id:
                sql = f"SELECT * FROM memories WHERE ({like_clauses}) AND project_id = ? ORDER BY id DESC LIMIT ?"
                params.extend([project_id, limit])
            elif not include_shared:
                return []
            else:
                sql = f"SELECT * FROM memories WHERE ({like_clauses}) ORDER BY id DESC LIMIT ?"
                params.append(limit)
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_memories(
        self, limit: int = 30, project_id: Optional[str] = None, include_shared: bool = True
    ) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if project_id and include_shared:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE project_id IS NULL OR project_id = ? ORDER BY id DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            elif project_id:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE project_id = ? ORDER BY id DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            elif not include_shared:
                rows = []
            else:
                rows = conn.execute("SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get_memory(self, memory_id: int) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return dict(row) if row else None

    def delete_memory(self, memory_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            return cur.rowcount > 0

    def add_lesson(
        self,
        error_signature: str,
        resolution: str,
        project_id: Optional[str] = None,
        domain: Optional[str] = None,
        verified: bool = True,
    ) -> int:
        sig = (error_signature or "").strip()[:500]
        res = (resolution or "").strip()[:2000]
        if not sig or not res:
            return 0
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO episodic_lessons (project_id, error_signature, resolution, domain, verified, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (project_id, sig, res, domain, 1 if verified else 0, time.time()),
            )
            return int(cur.lastrowid)

    def recall_lessons(
        self,
        error_text: str,
        limit: int = 5,
        project_id: Optional[str] = None,
        include_shared: bool = True,
    ) -> List[Dict[str, Any]]:
        tokens = [t for t in re.findall(r"[\w]{3,}", error_text or "")][:8]
        with self._lock, self._connect() as conn:
            if not tokens and project_id and not include_shared:
                rows = conn.execute(
                    "SELECT * FROM episodic_lessons WHERE project_id = ? ORDER BY id DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
                return [dict(r) for r in rows]
            if not tokens and not include_shared:
                return []
            if not tokens:
                rows = conn.execute(
                    "SELECT * FROM episodic_lessons ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
                return [dict(r) for r in rows]
            clauses = " OR ".join("(error_signature LIKE ? OR resolution LIKE ?)" for _ in tokens)
            params: List[Any] = []
            for t in tokens:
                params.extend([f"%{t}%", f"%{t}%"])
            if project_id and include_shared:
                sql = f"SELECT * FROM episodic_lessons WHERE ({clauses}) AND (project_id IS NULL OR project_id = ?) ORDER BY verified DESC, id DESC LIMIT ?"
                params.extend([project_id, limit])
            elif project_id:
                sql = f"SELECT * FROM episodic_lessons WHERE ({clauses}) AND project_id = ? ORDER BY verified DESC, id DESC LIMIT ?"
                params.extend([project_id, limit])
            elif not include_shared:
                return []
            else:
                sql = f"SELECT * FROM episodic_lessons WHERE ({clauses}) ORDER BY verified DESC, id DESC LIMIT ?"
                params.append(limit)
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def append_chat(
        self,
        role: str,
        content: str,
        project_id: Optional[str] = None,
        rev_id: Optional[str] = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO chat_history (project_id, role, content, rev_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (project_id, role, content, rev_id, time.time()),
            )

    def get_chat_history(self, limit: int = 20, project_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if project_id:
                rows = conn.execute(
                    "SELECT role, content, project_id, rev_id, created_at FROM chat_history WHERE project_id = ? ORDER BY id DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT role, content, project_id, rev_id, created_at FROM chat_history ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def extract_and_save_from_prompt(self, prompt: str, project_id: Optional[str] = None) -> None:
        """No hardcoded entity lists; explicit memory writes go through add_memory / agent tool."""
        _ = (prompt, project_id)

    def build_system_context(
        self, project_id: Optional[str] = None, query: str = "", include_shared: bool = True
    ) -> str:
        mems = self.search_memories(query, limit=12, project_id=project_id, include_shared=include_shared) if query else self.list_memories(limit=15, project_id=project_id, include_shared=include_shared)
        if not mems:
            return ""
        lines = [f"- [{m['category']}] {m['content']}" for m in mems]
        return "PERSISTENT PROJECT MEMORY:\n" + "\n".join(lines)
