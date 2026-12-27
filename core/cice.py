# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Caldrexa Intelligence & Control Engine (CICE).

Small, dependency-free control-plane facade around the existing queue and
executor.  It provides one stable API for validation, durable run submission,
control operations, provenance, and redacted observability.  The legacy
executor remains usable; CICE is deliberately additive.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

from core.pipeline_engine import CaldrexaPipelineExecutor
from core.queue.job_store import JobStore
from core.workflow_model import normalize_workflow


class CICE:
    """Native control facade with durable, restart-safe execution records."""

    def __init__(self, db_path: Optional[str] = None, job_store: Optional[JobStore] = None):
        self.job_store = job_store or JobStore(db_path or os.path.join("data", "caldrexa_jobs.db"))
        self.executor = CaldrexaPipelineExecutor()
        self.db_path = self.job_store.db_path
        self._init_records()

    def _init_records(self) -> None:
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cice_lineage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                    node_id TEXT NOT NULL, parent_run_id TEXT, input_digest TEXT,
                    output_digest TEXT, input_type TEXT, output_type TEXT,
                    input_bytes INTEGER, output_bytes INTEGER,
                    input_schema_json TEXT, output_schema_json TEXT,
                    metadata_json TEXT NOT NULL, created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_cice_lineage_run ON cice_lineage(run_id);
                CREATE TABLE IF NOT EXISTS cice_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, action TEXT NOT NULL,
                    actor TEXT NOT NULL, details_json TEXT NOT NULL, created_at REAL NOT NULL
                );
            """)
            existing = {row[1] for row in db.execute("PRAGMA table_info(cice_lineage)").fetchall()}
            for column, definition in {
                "input_bytes": "INTEGER", "output_bytes": "INTEGER",
                "input_schema_json": "TEXT", "output_schema_json": "TEXT",
            }.items():
                if column not in existing:
                    db.execute(f"ALTER TABLE cice_lineage ADD COLUMN {column} {definition}")

    @contextmanager
    def _connect(self):
        with self.job_store._lock, self.job_store._connect() as db:
            yield db

    @staticmethod
    def validate(nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> Dict[str, Any]:
        nodes, edges = normalize_workflow(nodes, edges)
        JobStore.validate_pipeline(nodes, edges)
        return {"nodes": nodes, "edges": edges, "node_count": len(nodes), "edge_count": len(edges)}

    def submit(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], context: Optional[Dict[str, Any]] = None) -> str:
        graph = self.validate(nodes, edges)
        run_id = self.job_store.enqueue_pipeline(graph["nodes"], graph["edges"], context or {})
        self.audit(run_id, "submit", {"nodes": graph["node_count"], "edges": graph["edge_count"]})
        return run_id

    def execute(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        graph = self.validate(nodes, edges)
        run_id = (context or {}).get("run_id") or f"run_{uuid.uuid4().hex[:12]}"
        ctx = {**(context or {}), "run_id": run_id}
        started = time.perf_counter()
        result = self.executor.execute_graph(graph["nodes"], graph["edges"], ctx)
        result.update({"run_id": run_id, "engine": "cice", "duration_ms": round((time.perf_counter() - started) * 1000, 2)})
        for node_id, output in result.get("results", {}).items():
            self.record_lineage(run_id, node_id, ctx.get("inputs", {}).get(node_id), output, {"status": result["status"]})
        self.audit(run_id, "execute", {"status": result["status"], "duration_ms": result["duration_ms"]})
        return result

    def cancel(self, run_id: str) -> bool:
        ok = self.job_store.cancel_run(run_id)
        if ok:
            self.audit(run_id, "cancel", {})
        return ok
    def pause(self, run_id: str) -> bool:
        ok = self.job_store.pause_run(run_id)
        if ok: self.audit(run_id, "pause", {})
        return ok
    def resume_paused(self, run_id: str) -> bool:
        ok = self.job_store.resume_paused_run(run_id)
        if ok: self.audit(run_id, "resume", {})
        return ok
    def resume(self, run_id: str, token: str) -> Optional[Dict[str, Any]]: return self.job_store.resume_run(run_id, token)

    def status(self, run_id: str) -> Optional[Dict[str, Any]]:
        """Return the canonical durable run view, including lineage."""
        status = self.job_store.get_run_status(run_id)
        if status is None:
            return None
        status["engine"] = "cice"
        status["lineage"] = self.lineage(run_id)
        return status

    def record_lineage(self, run_id: str, node_id: str, input_value: Any, output_value: Any, metadata: Optional[Dict[str, Any]] = None) -> None:
        def encoded(value: Any) -> Optional[bytes]:
            return None if value is None else json.dumps(value, sort_keys=True, default=str).encode()
        def schema(value: Any) -> Dict[str, Any]:
            if isinstance(value, dict):
                return {"kind": "object", "keys": sorted(str(key) for key in value.keys())[:200]}
            if isinstance(value, list):
                return {"kind": "array", "length": len(value), "item_types": sorted({type(item).__name__ for item in value})}
            return {"kind": type(value).__name__} if value is not None else {"kind": "null"}
        input_raw, output_raw = encoded(input_value), encoded(output_value)
        in_digest = hashlib.sha256(input_raw).hexdigest() if input_raw is not None else None
        out_digest = hashlib.sha256(output_raw).hexdigest() if output_raw is not None else None
        with self._connect() as db:
            db.execute("INSERT INTO cice_lineage (run_id,node_id,input_digest,output_digest,input_type,output_type,input_bytes,output_bytes,input_schema_json,output_schema_json,metadata_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (run_id, node_id, in_digest, out_digest, type(input_value).__name__, type(output_value).__name__,
                        len(input_raw) if input_raw is not None else None, len(output_raw) if output_raw is not None else None,
                        json.dumps(schema(input_value)), json.dumps(schema(output_value)), json.dumps(metadata or {}, default=str), time.time()))

    def lineage(self, run_id: str) -> List[Dict[str, Any]]:
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM cice_lineage WHERE run_id=? ORDER BY id", (run_id,))]

    def audit(self, run_id: Optional[str], action: str, details: Dict[str, Any], actor: str = "system") -> None:
        with self._connect() as db:
            db.execute("INSERT INTO cice_audit (run_id,action,actor,details_json,created_at) VALUES (?,?,?,?,?)", (run_id, action, actor, json.dumps(details, default=str), time.time()))

    def audit_records(self, run_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            if run_id:
                rows = db.execute("SELECT * FROM cice_audit WHERE run_id=? ORDER BY id DESC LIMIT ?", (run_id, limit))
            else:
                rows = db.execute("SELECT * FROM cice_audit ORDER BY id DESC LIMIT ?", (limit,))
            return [dict(row) for row in rows]

    def prune_records(self, retention_days: int = 30, max_rows: int = 1_000_000) -> Dict[str, int]:
        retention_days = max(1, min(int(retention_days), 3650))
        max_rows = max(1000, min(int(max_rows), 10_000_000))
        cutoff = time.time() - retention_days * 86400
        removed = {"lineage_expired": 0, "audit_expired": 0, "lineage_excess": 0, "audit_excess": 0}
        with self._connect() as db:
            removed["lineage_expired"] = db.execute("DELETE FROM cice_lineage WHERE created_at < ?", (cutoff,)).rowcount
            removed["audit_expired"] = db.execute("DELETE FROM cice_audit WHERE created_at < ?", (cutoff,)).rowcount
            for table, key in (("cice_lineage", "lineage_excess"), ("cice_audit", "audit_excess")):
                excess = max(0, int(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) - max_rows)
                if excess:
                    db.execute(f"DELETE FROM {table} WHERE id IN (SELECT id FROM {table} ORDER BY id ASC LIMIT ?)", (excess,))
                removed[key] = excess
        removed.update({f"logs_{key}": value for key, value in self.job_store.prune_job_logs(retention_days, max_rows).items()})
        return removed

    def health(self) -> Dict[str, Any]:
        db_ok = True
        try:
            with self._connect() as db: db.execute("SELECT 1")
        except sqlite3.Error: db_ok = False
        return {"status": "healthy" if db_ok else "degraded", "database": db_ok, "platform": platform.system(), "engine": "cice", "metrics": self.metrics() if db_ok else {}}

    def metrics(self) -> Dict[str, Any]:
        """Return live queue metrics derived from durable job state."""
        with self._connect() as db:
            rows = db.execute("SELECT status, COUNT(*) FROM jobs GROUP BY status").fetchall()
            run_rows = db.execute("SELECT status, COUNT(*) FROM pipeline_runs GROUP BY status").fetchall()
            oldest = db.execute("SELECT MIN(created_at) FROM jobs WHERE status IN ('queued','pending','running')").fetchone()[0]
        now = time.time()
        telemetry: Dict[str, Any] = {"available": False}
        try:
            import psutil
            process = psutil.Process(os.getpid())
            disk_root = os.path.abspath(os.sep)
            telemetry = {
                "available": True,
                "cpu_percent": psutil.cpu_percent(interval=None),
                "memory_percent": psutil.virtual_memory().percent,
                "process_memory_mb": round(process.memory_info().rss / (1024 * 1024), 2),
                "disk_percent": psutil.disk_usage(disk_root).percent,
            }
        except (ImportError, OSError, psutil.Error if 'psutil' in locals() else OSError):
            pass
        gpu = {"available": False}
        nvidia = shutil.which("nvidia-smi")
        if nvidia:
            try:
                from core.windows_process import hidden_process_kwargs
                completed = subprocess.run(
                    [nvidia, "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=3, check=True,
                    **hidden_process_kwargs(),
                )
                gpu_rows = []
                for line in completed.stdout.splitlines():
                    values = [item.strip() for item in line.split(",")]
                    if len(values) == 3:
                        gpu_rows.append({"utilization_percent": float(values[0]), "memory_used_mb": float(values[1]), "memory_total_mb": float(values[2])})
                if gpu_rows:
                    gpu = {"available": True, "devices": gpu_rows}
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        worker_info = self.job_store.worker_health()
        return {
            "jobs_by_status": {str(status): int(count) for status, count in rows},
            "runs_by_status": {str(status): int(count) for status, count in run_rows},
            "queue_depth": sum(int(count) for status, count in rows if status in {"queued", "pending"}),
            "active_jobs": sum(int(count) for status, count in rows if status == "running"),
            "active_workers": sum(
                1 for worker in worker_info.get("workers", [])
                if worker.get("healthy") and worker.get("status") in {"busy", "running"}
            ),
            "oldest_pending_seconds": round(max(0.0, now - float(oldest)), 3) if oldest else 0.0,
            "timestamp": now,
            "system": telemetry,
            "workers": worker_info,
            "gpu": gpu,
        }
