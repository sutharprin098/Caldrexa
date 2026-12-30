# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from contextlib import closing
from typing import Any, Dict, Iterator, List, Optional

from core.workflow_model import normalize_workflow


DEFAULT_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data",
    "caldrexa_jobs.db",
)


class JobStore:
    """SQLite (WAL) backed job queue and DAG state store."""

    def __init__(self, db_path: Optional[str] = None):
        # Separate server instances must be able to use isolated queues; a
        # shared implicit database lets one instance claim another's jobs.
        self.db_path = db_path or os.environ.get("CALDREXA_JOB_DB_PATH") or DEFAULT_DB_PATH
        os.makedirs(os.path.dirname(self.db_path) or ".", exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    nodes_json TEXT NOT NULL,
                    edges_json TEXT NOT NULL,
                    context_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    finished_at REAL,
                    priority INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    node_type TEXT NOT NULL,
                    node_title TEXT NOT NULL,
                    worker_tag TEXT NOT NULL DEFAULT 'default',
                    status TEXT NOT NULL,
                    dependencies_json TEXT NOT NULL,
                    input_bindings_json TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    node_data_json TEXT NOT NULL,
                    result_json TEXT,
                    error TEXT,
                    created_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_status_tag ON jobs(status, worker_tag, created_at);
                CREATE INDEX IF NOT EXISTS idx_jobs_run_id ON jobs(run_id);

                CREATE TABLE IF NOT EXISTS job_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_job_logs_job_id ON job_logs(job_id, id);

                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    node_id TEXT NOT NULL,
                    message TEXT NOT NULL,
                    metric_key TEXT,
                    metric_value TEXT,
                    created_at REAL NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS workers (
                    worker_id TEXT PRIMARY KEY,
                    worker_tag TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    last_seen REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_workers_seen ON workers(last_seen);
                """
            )
            # Additive migrations for databases created before the canonical
            # workflow envelope was introduced.
            migrations = {
                "pipeline_runs": {
                    "mode": "TEXT NOT NULL DEFAULT 'manual'",
                    "workflow_version": "INTEGER NOT NULL DEFAULT 1",
                },
                "jobs": {
                    "type_version": "INTEGER NOT NULL DEFAULT 1",
                    "attempt": "INTEGER NOT NULL DEFAULT 0",
                    "max_tries": "INTEGER NOT NULL DEFAULT 1",
                    "retry_on_fail": "INTEGER NOT NULL DEFAULT 1",
                    "continue_on_fail": "INTEGER NOT NULL DEFAULT 0",
                    "execution_json": "TEXT",
                    "wait_token": "TEXT",
                    "resume_at": "REAL",
                    "resume_requested": "INTEGER NOT NULL DEFAULT 0",
                    "priority": "INTEGER NOT NULL DEFAULT 0",
                    "owner_worker_id": "TEXT",
                },
            }
            for table, columns in migrations.items():
                existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                for column, definition in columns.items():
                    if column not in existing:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def enqueue_pipeline(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        from core.secrets_vault import protect_workflow_secrets
        context = dict(context or {})
        nodes, edges = normalize_workflow(nodes, edges, context.get("connections"))
        nodes = protect_workflow_secrets({"nodes": nodes}).get("nodes", [])
        self.validate_pipeline(nodes, edges)
        max_nodes = max(1, int(os.environ.get("CALDREXA_MAX_NODES_PER_RUN", "10000")))
        if len(nodes) > max_nodes:
            raise ValueError(f"Pipeline exceeds the configured node limit ({max_nodes})")
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        now = time.time()

        deps_by_node: Dict[str, List[str]] = {n["id"]: [] for n in nodes}
        bindings_by_node: Dict[str, List[Dict[str, Any]]] = {n["id"]: [] for n in nodes}

        for edge in edges:
            src = edge.get("source")
            tgt = edge.get("target")
            if src in deps_by_node and tgt in deps_by_node:
                if src not in deps_by_node[tgt]:
                    deps_by_node[tgt].append(src)
                bindings_by_node[tgt].append(
                    {
                        "source_node": src,
                        "source_port": edge.get("sourceHandle") or edge.get("source_port") or "output",
                        "target_port": edge.get("targetHandle") or edge.get("target_port") or "input",
                    }
                )

        with self._lock, self._connect() as conn:
            max_queue = max(0, int(os.environ.get("CALDREXA_MAX_QUEUE_DEPTH", "0") or 0))
            if max_queue:
                queued = conn.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','pending','running')").fetchone()[0]
                if queued + len(nodes) > max_queue:
                    raise ValueError("Caldrexa queue is at its configured capacity; retry after work drains")
            conn.execute(
                """
                INSERT INTO pipeline_runs (run_id, status, nodes_json, edges_json, context_json, mode, workflow_version, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    "running",
                    json.dumps(nodes),
                    json.dumps(edges),
                    json.dumps(context),
                    str(context.get("mode") or "manual"),
                    int(context.get("workflow_version") or 1),
                    now,
                ),
            )

            for node in nodes:
                node_id = node["id"]
                node_data = node.get("data", {})
                node_type = node.get("type") or node_data.get("node_type") or "custom_python"
                node_title = node_data.get("title") or node_data.get("label") or node_type
                worker_tag = node_data.get("worker_tag") or "default"
                config = {
                    **(node_data.get("config", {}) if isinstance(node_data.get("config"), dict) else {}),
                    **(node.get("parameters", {}) if isinstance(node.get("parameters"), dict) else {}),
                }
                deps = deps_by_node.get(node_id, [])
                initial_status = "queued" if not deps else "pending"
                max_tries = max(1, int(config.get("maxTries", config.get("max_tries", 1)) or 1))
                retry_on_fail = 1 if config.get("retryOnFail", config.get("retry_on_fail", True)) else 0
                continue_on_fail = 1 if config.get("continueOnFail", config.get("continue_on_fail", False)) else 0
                priority = max(-100, min(100, int(config.get("priority", context.get("priority", 0)) or 0)))

                conn.execute(
                    """
                    INSERT INTO jobs (
                        job_id, run_id, node_id, node_type, node_title, worker_tag,
                        status, dependencies_json, input_bindings_json, config_json,
                        node_data_json, type_version, max_tries, retry_on_fail, continue_on_fail, priority, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"job_{uuid.uuid4().hex[:12]}",
                        run_id,
                        node_id,
                        node_type,
                        node_title,
                        worker_tag,
                        initial_status,
                        json.dumps(deps),
                        json.dumps(bindings_by_node.get(node_id, [])),
                        json.dumps(config),
                        json.dumps(node_data),
                        int(node.get("typeVersion") or 1),
                        max_tries,
                        retry_on_fail,
                        continue_on_fail,
                        priority,
                        now,
                    ),
                )

        return run_id

    @staticmethod
    def validate_pipeline(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> None:
        """Reject malformed DAGs before they can leave jobs pending forever."""
        if not nodes:
            raise ValueError("Pipeline has no nodes")
        node_ids = [str(node.get("id") or "").strip() for node in nodes]
        if any(not node_id for node_id in node_ids):
            raise ValueError("Every pipeline node must have a non-empty id")
        if len(set(node_ids)) != len(node_ids):
            raise ValueError("Pipeline node ids must be unique")

        known = set(node_ids)
        indegree = {node_id: 0 for node_id in node_ids}
        adjacency = {node_id: [] for node_id in node_ids}
        seen_edges = set()
        for edge in edges or []:
            source = str(edge.get("source") or edge.get("source_node") or "").strip()
            target = str(edge.get("target") or edge.get("target_node") or "").strip()
            if source not in known or target not in known:
                raise ValueError(f"Edge references an unknown node: {source} -> {target}")
            if source == target:
                raise ValueError(f"Pipeline cannot contain a self-loop on node '{source}'")
            edge_key = (source, target)
            if edge_key in seen_edges:
                continue
            seen_edges.add(edge_key)
            adjacency[source].append(target)
            indegree[target] += 1

        ready = [node_id for node_id, degree in indegree.items() if degree == 0]
        visited = 0
        while ready:
            current = ready.pop()
            visited += 1
            for downstream in adjacency[current]:
                indegree[downstream] -= 1
                if indegree[downstream] == 0:
                    ready.append(downstream)
        if visited != len(node_ids):
            raise ValueError("Pipeline contains a cycle; connect nodes as a directed acyclic graph")

    def claim_next_job(self, worker_tags: Optional[List[str]] = None, worker_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        tags = worker_tags or ["default"]
        now = time.time()

        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            # A process crash must not leave a deployment with permanently
            # running jobs and downstream nodes stuck in pending forever.
            # Marking the stale node failed is safer than replaying a possibly
            # non-idempotent external API call.
            stale_after = min(max(float(os.environ.get("CALDREXA_JOB_STALE_SECONDS", "900")), 60.0), 86400.0)
            stale_before = now - stale_after
            stale_predicate = """status = 'running' AND started_at IS NOT NULL AND started_at < ?
                AND (owner_worker_id IS NULL OR NOT EXISTS (
                    SELECT 1 FROM workers WHERE workers.worker_id = jobs.owner_worker_id
                    AND workers.status = 'running' AND workers.last_seen >= ?
                ))"""
            stale_rows = conn.execute(f"SELECT DISTINCT run_id FROM jobs WHERE {stale_predicate}", (stale_before, stale_before)).fetchall()
            if stale_rows:
                conn.execute(
                    f"UPDATE jobs SET status = 'failed', error = ?, finished_at = ? WHERE {stale_predicate}",
                    (f"Worker heartbeat expired after {int(stale_after)} seconds", now, stale_before, stale_before),
                )
                conn.executemany(
                    "UPDATE pipeline_runs SET status = 'failed', finished_at = ? WHERE run_id = ? AND status = 'running'",
                    [(now, row["run_id"]) for row in stale_rows],
                )
            # Timed waits are resumed by the worker queue. Approval waits
            # have no resume_at and remain blocked until the resume endpoint
            # receives their token.
            conn.execute(
                """
                UPDATE jobs SET status = 'queued', resume_requested = 1
                WHERE status = 'waiting' AND resume_at IS NOT NULL AND resume_at <= ?
                """,
                (now,),
            )
            conn.execute(
                """
                UPDATE pipeline_runs SET status = 'running', finished_at = NULL
                WHERE status = 'waiting' AND run_id IN (
                    SELECT run_id FROM jobs WHERE status = 'queued' AND resume_requested = 1
                )
                """
            )
            if "*" in tags:
                row = conn.execute(
                    """
                    SELECT * FROM jobs
                    WHERE status = 'queued' AND run_id IN (SELECT run_id FROM pipeline_runs WHERE status = 'running')
                    ORDER BY priority DESC, created_at ASC
                    LIMIT 1
                    """
                ).fetchone()
            else:
                placeholders = ",".join("?" for _ in tags)
                row = conn.execute(
                    f"""
                    SELECT * FROM jobs
                    WHERE status = 'queued' AND worker_tag IN ({placeholders})
                      AND run_id IN (SELECT run_id FROM pipeline_runs WHERE status = 'running')
                    ORDER BY priority DESC, created_at ASC
                    LIMIT 1
                    """,
                    tags,
                ).fetchone()

            if not row:
                # Keep stale-worker recovery and timed-wait transitions even
                # when no replacement job is available to claim.
                conn.commit()
                return None

            conn.execute(
                "UPDATE jobs SET status = 'running', started_at = ?, owner_worker_id = ?, attempt = COALESCE(attempt, 0) + 1 WHERE job_id = ?",
                (now, worker_id, row["job_id"]),
            )
            conn.commit()
            job = dict(row)
            job["status"] = "running"
            job["started_at"] = now
            job["attempt"] = int(job.get("attempt") or 0) + 1
            return job

    def retry_job(self, job_id: str, error: str) -> bool:
        """Queue another node attempt without losing execution history."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT attempt, max_tries, retry_on_fail, run_id FROM jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if not row or not row["retry_on_fail"] or int(row["attempt"] or 0) >= int(row["max_tries"] or 1):
                return False
            conn.execute(
                "UPDATE jobs SET status = 'queued', error = ?, finished_at = NULL WHERE job_id = ?",
                (error, job_id),
            )
            conn.execute(
                "UPDATE pipeline_runs SET status = 'running', finished_at = NULL WHERE run_id = ?",
                (row["run_id"],),
            )
            return True

    def wait_job(
        self,
        job_id: str,
        result: Dict[str, Any],
        wait_token: str,
        resume_at: Optional[float] = None,
    ) -> bool:
        """Persist a durable wait without marking the node as successful."""
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT run_id FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                return False
            conn.execute(
                """
                UPDATE jobs SET status = 'waiting', result_json = ?, execution_json = ?,
                    error = NULL, wait_token = ?, resume_at = ?, resume_requested = 0,
                    finished_at = ?
                WHERE job_id = ?
                """,
                (json.dumps(result), json.dumps(result.get("executionData", {})), wait_token, resume_at, now, job_id),
            )
            conn.execute(
                "UPDATE pipeline_runs SET status = 'waiting', finished_at = NULL WHERE run_id = ?",
                (row["run_id"],),
            )
            return True

    def resume_run(self, run_id: str, wait_token: str) -> Optional[Dict[str, Any]]:
        """Resume exactly one waiting node after validating its opaque token."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT job_id, wait_token FROM jobs WHERE run_id = ? AND status = 'waiting'",
                (run_id,),
            ).fetchall()
            if not rows:
                return None
            match = next((row for row in rows if row["wait_token"] and row["wait_token"] == wait_token), None)
            if not match:
                return None
            conn.execute(
                """
                UPDATE jobs SET status = 'queued', wait_token = NULL, resume_at = NULL,
                    resume_requested = 1, finished_at = NULL
                WHERE job_id = ?
                """,
                (match["job_id"],),
            )
            conn.execute(
                "UPDATE pipeline_runs SET status = 'running', finished_at = NULL WHERE run_id = ?",
                (run_id,),
            )
            return {"run_id": run_id, "job_id": match["job_id"]}

    def append_log(self, job_id: str, level: str, message: str) -> None:
        from core.log_redaction import redact_log_message
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO job_logs (job_id, timestamp, level, message) VALUES (?, ?, ?, ?)",
                (job_id, time.time(), level, redact_log_message(message)),
            )

    def register_worker(self, worker_id: str, worker_tag: str = "default") -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO workers (worker_id, worker_tag, status, started_at, last_seen) VALUES (?, ?, 'idle', ?, ?) ON CONFLICT(worker_id) DO UPDATE SET status='idle', last_seen=excluded.last_seen",
                (worker_id, worker_tag, now, now),
            )

    def heartbeat_worker(self, worker_id: str, status: str = "idle") -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE workers SET status = ?, last_seen = ? WHERE worker_id = ?", (status, time.time(), worker_id))

    def unregister_worker(self, worker_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM workers WHERE worker_id = ?", (worker_id,))

    def worker_health(self, stale_after: float = 60.0) -> Dict[str, Any]:
        now = time.time()
        cutoff = now - max(5.0, float(stale_after))
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM workers").fetchall()
        workers = []
        for row in rows:
            data = dict(row)
            data["healthy"] = float(data["last_seen"]) >= cutoff
            workers.append(data)
        return {"total": len(workers), "healthy": sum(1 for worker in workers if worker["healthy"]), "workers": workers}

    def prune_job_logs(self, retention_days: int = 30, max_rows: int = 1_000_000) -> Dict[str, int]:
        """Bound durable log growth; execution results remain untouched."""
        retention_days = max(1, min(int(retention_days), 3650))
        max_rows = max(1000, min(int(max_rows), 10_000_000))
        cutoff = time.time() - retention_days * 86400
        with self._lock, self._connect() as conn:
            old = conn.execute("DELETE FROM job_logs WHERE timestamp < ?", (cutoff,)).rowcount
            excess = max(0, int(conn.execute("SELECT COUNT(*) FROM job_logs").fetchone()[0]) - max_rows)
            if excess:
                conn.execute("DELETE FROM job_logs WHERE id IN (SELECT id FROM job_logs ORDER BY id ASC LIMIT ?)", (excess,))
            return {"expired": int(old), "excess": int(excess)}

    def is_run_cancelled(self, run_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT status FROM pipeline_runs WHERE run_id = ?", (run_id,)).fetchone()
        return bool(row and row["status"] == "cancelled")

    def cancel_run(self, run_id: str) -> bool:
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT status FROM pipeline_runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row or row["status"] in {"completed", "failed", "cancelled"}:
                return False
            conn.execute("UPDATE pipeline_runs SET status = 'cancelled', finished_at = ? WHERE run_id = ?", (now, run_id))
            conn.execute("UPDATE jobs SET status = 'cancelled', wait_token = NULL, resume_at = NULL, finished_at = ? WHERE run_id = ? AND status IN ('queued', 'pending', 'waiting')", (now, run_id))
        return True

    def pause_run(self, run_id: str) -> bool:
        """Pause queued work at safe boundaries; running nodes finish safely."""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT status FROM pipeline_runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row or row["status"] in {"completed", "failed", "cancelled"}:
                return False
            conn.execute("UPDATE pipeline_runs SET status = 'paused', finished_at = NULL WHERE run_id = ?", (run_id,))
            conn.execute("UPDATE jobs SET status = 'paused' WHERE run_id = ? AND status IN ('queued', 'pending')", (run_id,))
            return True

    def resume_paused_run(self, run_id: str) -> bool:
        """Resume a run paused by the control plane without stranding dependent jobs."""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT status FROM pipeline_runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row or row["status"] != "paused":
                return False
            completed_rows = conn.execute(
                "SELECT node_id FROM jobs WHERE run_id = ? AND status = 'completed'",
                (run_id,),
            ).fetchall()
            completed_ids = {str(r["node_id"]) for r in completed_rows}
            paused = conn.execute(
                "SELECT job_id, dependencies_json FROM jobs WHERE run_id = ? AND status = 'paused'",
                (run_id,),
            ).fetchall()
            for job in paused:
                try:
                    dependencies = json.loads(job["dependencies_json"] or "[]")
                except json.JSONDecodeError:
                    dependencies = []
                if not dependencies or all(str(dep) in completed_ids for dep in dependencies):
                    conn.execute("UPDATE jobs SET status = 'queued' WHERE job_id = ?", (job["job_id"],))
                else:
                    conn.execute("UPDATE jobs SET status = 'pending' WHERE job_id = ?", (job["job_id"],))
            conn.execute("UPDATE pipeline_runs SET status = 'running', finished_at = NULL WHERE run_id = ?", (run_id,))
            return True

    def get_run_context(self, run_id: str) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT context_json FROM pipeline_runs WHERE run_id = ?", (run_id,)).fetchone()
        if not row:
            return {}
        try:
            value = json.loads(row["context_json"] or "{}")
            return value if isinstance(value, dict) else {}
        except json.JSONDecodeError:
            return {}

    def update_run_context(self, run_id: str, context: Dict[str, Any]) -> bool:
        """Persist refreshed encrypted workflow context without exposing tokens."""
        encoded = json.dumps(context if isinstance(context, dict) else {}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                "UPDATE pipeline_runs SET context_json = ? WHERE run_id = ?",
                (encoded, run_id),
            )
        return cursor.rowcount == 1

    def get_upstream_outputs(self, run_id: str, dependency_node_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        if not dependency_node_ids:
            return {}
        placeholders = ",".join("?" for _ in dependency_node_ids)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT node_id, result_json FROM jobs
                WHERE run_id = ? AND node_id IN ({placeholders}) AND status = 'completed'
                """,
                [run_id, *dependency_node_ids],
            ).fetchall()

        outputs: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            if row["result_json"]:
                res = json.loads(row["result_json"])
                outputs[row["node_id"]] = res.get("outputs", res)
        return outputs

    def complete_job(self, job_id: str, result: Dict[str, Any]) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT run_id FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not row:
                return
            run_id = row["run_id"]

            conn.execute(
                """
                UPDATE jobs SET status = 'completed', result_json = ?, execution_json = ?, error = NULL,
                    wait_token = NULL, resume_at = NULL, resume_requested = 0, finished_at = ?
                WHERE job_id = ?
                """,
                (json.dumps(result), json.dumps(result.get("executionData", {})), now, job_id),
            )

            all_jobs = conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,)).fetchall()
            completed_nodes = {j["node_id"] for j in all_jobs if j["status"] == "completed"}

            for j in all_jobs:
                if j["status"] == "pending":
                    deps = json.loads(j["dependencies_json"])
                    if all(d in completed_nodes for d in deps):
                        conn.execute("UPDATE jobs SET status = 'queued' WHERE job_id = ?", (j["job_id"],))

            if all(j["status"] == "completed" for j in all_jobs):
                conn.execute(
                    "UPDATE pipeline_runs SET status = 'completed', finished_at = ? WHERE run_id = ?",
                    (now, run_id),
                )

    def fail_job(self, job_id: str, error: str) -> None:
        from core.log_redaction import redact_log_message
        now = time.time()
        safe_error = redact_log_message(error)
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT run_id FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            run_row = conn.execute("SELECT status FROM pipeline_runs WHERE run_id = ?", (row["run_id"],)).fetchone() if row else None
            run_cancelled = bool(run_row and run_row["status"] == "cancelled")
            conn.execute(
                "UPDATE jobs SET status = ?, error = ?, finished_at = ? WHERE job_id = ?",
                ("cancelled" if run_cancelled else "failed", safe_error, now, job_id),
            )
            if row and not run_cancelled:
                conn.execute(
                    "UPDATE pipeline_runs SET status = 'failed', finished_at = ? WHERE run_id = ?",
                    (now, row["run_id"]),
                )

    def retry_from_node(self, run_id: str, node_id: str) -> bool:
        """Reset node_id to queued and its downstream dependents to pending without touching completed parents."""
        with self._lock, self._connect() as conn:
            jobs = conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,)).fetchall()
            if not jobs:
                return False

            downstream: set = {node_id}
            changed = True
            while changed:
                changed = False
                for j in jobs:
                    deps = json.loads(j["dependencies_json"])
                    if j["node_id"] not in downstream and any(d in downstream for d in deps):
                        downstream.add(j["node_id"])
                        changed = True

            conn.execute(
                "UPDATE pipeline_runs SET status = 'running', finished_at = NULL WHERE run_id = ?",
                (run_id,),
            )

            for j in jobs:
                if j["node_id"] == node_id:
                    conn.execute(
                        """
                        UPDATE jobs SET status = 'queued', result_json = NULL, error = NULL,
                            started_at = NULL, finished_at = NULL, wait_token = NULL,
                            resume_at = NULL, resume_requested = 0
                        WHERE job_id = ?
                        """,
                        (j["job_id"],),
                    )
                elif j["node_id"] in downstream:
                    conn.execute(
                        """
                        UPDATE jobs SET status = 'pending', result_json = NULL, error = NULL,
                            started_at = NULL, finished_at = NULL, wait_token = NULL,
                            resume_at = NULL, resume_requested = 0
                        WHERE job_id = ?
                        """,
                        (j["job_id"],),
                    )
            return True

    def record_alert(
        self,
        run_id: str,
        node_id: str,
        message: str,
        metric_key: Optional[str] = None,
        metric_value: Any = None,
    ) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO alerts (run_id, node_id, message, metric_key, metric_value, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, node_id, message, metric_key, json.dumps(metric_value), time.time()),
            )
            return int(cur.lastrowid)

    def get_alerts(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["metric_value"] = json.loads(d["metric_value"]) if d["metric_value"] else None
            except Exception:
                pass
            out.append(d)
        return out

    def get_run_status(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            run_row = conn.execute("SELECT * FROM pipeline_runs WHERE run_id = ?", (run_id,)).fetchone()
            if not run_row:
                return None

            job_rows = conn.execute(
                "SELECT * FROM jobs WHERE run_id = ? ORDER BY created_at ASC", (run_id,)
            ).fetchall()

            job_ids = [j["job_id"] for j in job_rows]
            logs_by_job: Dict[str, List[Dict[str, Any]]] = {jid: [] for jid in job_ids}
            if job_ids:
                placeholders = ",".join("?" for _ in job_ids)
                all_log_rows = conn.execute(
                    f"SELECT job_id, timestamp, level, message FROM job_logs WHERE job_id IN ({placeholders}) ORDER BY id ASC",
                    tuple(job_ids),
                ).fetchall()
                for l in all_log_rows:
                    logs_by_job.setdefault(l["job_id"], []).append({
                        "timestamp": l["timestamp"],
                        "level": l["level"],
                        "message": l["message"],
                    })

            jobs_out = []
            for j in job_rows:
                jobs_out.append(
                    {
                        "job_id": j["job_id"],
                        "node_id": j["node_id"],
                        "node_type": j["node_type"],
                        "node_title": j["node_title"],
                        "worker_tag": j["worker_tag"],
                        "status": j["status"],
                        "type_version": j["type_version"] if "type_version" in j.keys() else 1,
                        "attempt": j["attempt"] if "attempt" in j.keys() else 0,
                        "max_tries": j["max_tries"] if "max_tries" in j.keys() else 1,
                        "result": json.loads(j["result_json"]) if j["result_json"] else None,
                        "execution_data": json.loads(j["execution_json"]) if j["execution_json"] else {},
                        "waiting": j["status"] == "waiting",
                        "resume_at": j["resume_at"] if "resume_at" in j.keys() else None,
                        # The token is returned only to the owner of this
                        # authenticated local run-status request.
                        "resume_token": j["wait_token"] if j["status"] == "waiting" else None,
                        "error": j["error"],
                        "started_at": j["started_at"],
                        "finished_at": j["finished_at"],
                        "logs": logs_by_job.get(j["job_id"], []),
                    }
                )

            return {
                "run_id": run_row["run_id"],
                "status": run_row["status"],
                "mode": run_row["mode"] if "mode" in run_row.keys() else "manual",
                "workflow_version": run_row["workflow_version"] if "workflow_version" in run_row.keys() else 1,
                "created_at": run_row["created_at"],
                "finished_at": run_row["finished_at"],
                "jobs": jobs_out,
            }

    def get_latest_run_for_project(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT run_id, context_json FROM pipeline_runs ORDER BY created_at DESC LIMIT 100").fetchall()
        for row in rows:
            try:
                context = json.loads(row["context_json"] or "{}")
            except json.JSONDecodeError:
                context = {}
            if str(context.get("project_id") or "") == str(project_id):
                return self.get_run_status(row["run_id"])
        return None

    def backup_to(self, backup_path: str) -> Dict[str, Any]:
        """Create a consistent SQLite backup without stopping workers."""
        target = os.path.abspath(backup_path)
        if target == os.path.abspath(self.db_path):
            raise ValueError("Backup path must differ from the live job database")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with self._lock, self._connect() as source, closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
            destination.commit()
        with closing(sqlite3.connect(target)) as check:
            integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
            runs = check.execute("SELECT COUNT(*) FROM pipeline_runs").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Backup integrity check failed: {integrity}")
        return {"path": target, "integrity": integrity, "pipeline_runs": int(runs), "created_at": time.time()}

    @staticmethod
    def verify_backup(backup_path: str) -> Dict[str, Any]:
        path = os.path.abspath(backup_path)
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        with closing(sqlite3.connect(path)) as db:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        if integrity != "ok":
            raise RuntimeError(f"Backup integrity check failed: {integrity}")
        return {"path": path, "integrity": integrity, "tables": tables}

    @staticmethod
    def restore_backup(backup_path: str, target_path: str) -> Dict[str, Any]:
        """Restore a verified backup into a new database path."""
        source_path = os.path.abspath(backup_path)
        target = os.path.abspath(target_path)
        if source_path == target:
            raise ValueError("Restore target must differ from the backup")
        JobStore.verify_backup(source_path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with closing(sqlite3.connect(source_path)) as source, closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
            destination.commit()
        result = JobStore.verify_backup(target)
        result["restored_from"] = source_path
        return result
