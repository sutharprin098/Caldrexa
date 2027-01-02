# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import tempfile
import os
import shutil
import sqlite3
from unittest.mock import patch
from fastapi.testclient import TestClient

from core.cice import CICE
from backend.server import app


def test_cice_validates_submits_and_records_lineage():
    tmp = tempfile.mkdtemp()
    try:
        cice = CICE(db_path=f"{tmp}/jobs.db")
        nodes = [
            {"id": "a", "type": "manual_trigger", "data": {"title": "Input", "config": {}}},
            {"id": "b", "type": "condition", "data": {"title": "Check", "config": {}}},
        ]
        edges = [{"source": "a", "target": "b"}]
        graph = cice.validate(nodes, edges)
        assert graph["node_count"] == 2
        run_id = cice.submit(nodes, edges, {"mode": "test"})
        assert run_id.startswith("run_")
        assert cice.health()["database"] is True
        cice.record_lineage(run_id, "a", {"value": 1}, {"value": 2})
        record = cice.lineage(run_id)[0]
        assert record["node_id"] == "a"
        assert record["input_bytes"] > 0
        assert '"value"' in record["input_schema_json"]
    finally:
        # SQLite WAL handles can outlive a connection briefly on Windows.
        # The directory is test-only and cleanup is best-effort.
        try:
            shutil.rmtree(tmp)
        except PermissionError:
            pass


def test_cice_rejects_cycles():
    cice = CICE(db_path=f"{tempfile.mkdtemp()}/jobs.db")
    nodes = [{"id": "a"}, {"id": "b"}]
    try:
        cice.validate(nodes, [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}])
    except ValueError as exc:
        assert "cycle" in str(exc).lower()
    else:
        raise AssertionError("cycle was accepted")


def test_cice_control_api_reports_live_state():
    client = TestClient(app)
    health = client.get("/api/cice/health")
    metrics = client.get("/api/cice/metrics")
    assert health.status_code == 200
    assert health.json()["engine"] == "cice"
    assert client.get("/api/v1/cice/health").json()["engine"] == "cice"
    assert metrics.status_code == 200
    assert "queue_depth" in metrics.json()
    assert "system" in metrics.json()
    assert "gpu" in metrics.json()


def test_priority_and_pause_resume_are_durable():
    with tempfile.TemporaryDirectory() as tmp:
        cice = CICE(db_path=f"{tmp}/jobs.db")
        low = cice.submit([{"id": "low", "data": {"config": {}}}], [], {"priority": 1})
        high = cice.submit([{"id": "high", "data": {"config": {}}}], [], {"priority": 10})
        job = cice.job_store.claim_next_job(["*"])
        assert job["run_id"] == high
        assert cice.pause(low) is True
        assert cice.status(low)["status"] == "paused"
        assert cice.job_store.claim_next_job(["*"]) is None
        assert cice.resume_paused(low) is True
        assert cice.status(low)["status"] == "running"
        assert cice.job_store.claim_next_job(["*"])["run_id"] == low


def test_job_store_backup_is_integrity_checked():
    from core.queue.job_store import JobStore
    with tempfile.TemporaryDirectory() as tmp:
        live = JobStore(f"{tmp}/live.db")
        live.enqueue_pipeline([{"id": "n", "data": {"config": {}}}], [], {})
        backup = live.backup_to(f"{tmp}/backup.db")
        assert backup["integrity"] == "ok"
        assert JobStore.verify_backup(f"{tmp}/backup.db")["integrity"] == "ok"
        restored = JobStore.restore_backup(f"{tmp}/backup.db", f"{tmp}/restored.db")
        assert restored["integrity"] == "ok"


def test_corrupted_backup_is_rejected_before_restore():
    from core.queue.job_store import JobStore
    with tempfile.TemporaryDirectory() as tmp:
        corrupt = f"{tmp}/corrupt.db"
        with open(corrupt, "wb") as handle:
            handle.write(b"not a sqlite database")
        with __import__("pytest").raises((sqlite3.DatabaseError, RuntimeError)):
            JobStore.verify_backup(corrupt)


def test_cice_reports_degraded_health_when_database_is_unavailable():
    with tempfile.TemporaryDirectory() as tmp:
        engine = CICE(db_path=f"{tmp}/jobs.db")
        with patch.object(engine, "_connect", side_effect=sqlite3.OperationalError("database offline")):
            health = engine.health()
        assert health["status"] == "degraded"
        assert health["database"] is False


def test_stale_claimed_job_is_failed_on_next_worker_claim():
    from core.queue.job_store import JobStore
    with tempfile.TemporaryDirectory() as tmp:
        store = JobStore(f"{tmp}/jobs.db")
        run_id = store.enqueue_pipeline([{"id": "n", "data": {"config": {}}}], [], {})
        claimed = store.claim_next_job(["*"])
        assert claimed and claimed["run_id"] == run_id
        with store._connect() as conn:
            conn.execute("UPDATE jobs SET started_at = ? WHERE job_id = ?", (0, claimed["job_id"]))
        import os
        with patch.dict(os.environ, {"CALDREXA_JOB_STALE_SECONDS": "60"}):
            assert store.claim_next_job(["*"]) is None
        status = store.get_run_status(run_id)
        assert status["status"] == "failed"
        assert status["jobs"][0]["status"] == "failed"


def test_long_running_job_remains_active_while_owning_worker_has_heartbeat():
    from core.queue.job_store import JobStore
    with tempfile.TemporaryDirectory() as tmp:
        store = JobStore(f"{tmp}/jobs.db")
        run_id = store.enqueue_pipeline([{"id": "n", "data": {"config": {}}}], [], {})
        store.register_worker("active-worker", "*")
        store.heartbeat_worker("active-worker", "running")
        claimed = store.claim_next_job(["*"], worker_id="active-worker")
        with store._connect() as conn:
            conn.execute("UPDATE jobs SET started_at = 0 WHERE job_id = ?", (claimed["job_id"],))
        with patch.dict(os.environ, {"CALDREXA_JOB_STALE_SECONDS": "60"}):
            assert store.claim_next_job(["*"]) is None
            assert store.get_run_status(run_id)["status"] == "running"
            with store._connect() as conn:
                conn.execute("UPDATE workers SET last_seen = 0 WHERE worker_id = ?", ("active-worker",))
            assert store.claim_next_job(["*"]) is None
        status = store.get_run_status(run_id)
        assert status["status"] == "failed"
        assert "heartbeat expired" in status["jobs"][0]["error"]


def test_worker_health_tracks_registration_and_removal():
    from core.queue.job_store import JobStore
    with tempfile.TemporaryDirectory() as tmp:
        store = JobStore(f"{tmp}/jobs.db")
        store.register_worker("w1", "gis")
        assert store.worker_health()["healthy"] == 1
        store.heartbeat_worker("w1", "running")
        assert store.worker_health()["workers"][0]["status"] == "running"
        store.unregister_worker("w1")
        assert store.worker_health()["total"] == 0


def test_cice_metrics_count_running_workers():
    from core.queue.job_store import JobStore
    with tempfile.TemporaryDirectory() as tmp:
        engine = CICE(db_path=f"{tmp}/jobs.db")
        engine.job_store.register_worker("w1", "gis")
        engine.job_store.heartbeat_worker("w1", "running")
        assert engine.metrics()["active_workers"] == 1


def test_worker_lineage_persists_resource_snapshots():
    import json
    from core.queue.worker import CaldrexaWorker
    with tempfile.TemporaryDirectory() as tmp:
        engine = CICE(db_path=f"{tmp}/jobs.db")
        run_id = engine.submit([{"id": "trigger", "type": "trigger", "data": {"config": {"mode": "manual"}}}], [], {})
        worker = CaldrexaWorker(store=engine.job_store, poll_interval=0.01)
        try:
            assert worker.run_once() is True
        finally:
            worker.stop()
        metadata = json.loads(engine.lineage(run_id)[0]["metadata_json"])
        assert "resource_start" in metadata
        assert "resource_end" in metadata


def test_control_roles_protect_destructive_actions():
    import os
    client = TestClient(app)
    with patch.dict(os.environ, {
        "CALDREXA_API_TOKEN": "root-token",
        "CALDREXA_ROLE_TOKENS": '{"viewer":["read-token"],"operator":["ops-token"]}',
    }, clear=False):
        assert client.get("/api/cice/health", headers={"Authorization": "Bearer read-token"}).status_code == 200
        denied = client.post("/api/cice/run/missing/pause", headers={"Authorization": "Bearer read-token"})
        assert denied.status_code == 403
        allowed = client.post("/api/cice/run/missing/pause", headers={"Authorization": "Bearer ops-token"})
        assert allowed.status_code == 409


def test_hosted_anonymous_cannot_run_or_read_workflow_data():
    import os
    import backend.server as server
    client = TestClient(app)
    with patch.dict(os.environ, {"RENDER": "true"}, clear=False), \
         patch.object(server, "_desktop_cookie_user", return_value=None):
        for path, payload in [
            ("/api/execute/pipeline", {"nodes": [], "edges": []}),
            ("/api/agent/plan", {"prompt": "plan"}),
            ("/api/chat/message", {"message": "hello"}),
        ]:
            response = client.post(path, json=payload)
            assert response.status_code == 403, (path, response.text)
        assert client.get("/api/jobs/run/unknown").status_code == 401


def test_hosted_signed_user_cannot_read_another_users_run():
    import os
    import backend.server as server

    class Store:
        def get_run_context(self, _run_id):
            return {"run_owner": "other@example.com"}

        def get_run_status(self, _run_id):
            raise AssertionError("owner check must precede status lookup")

    client = TestClient(app)
    with patch.dict(os.environ, {"RENDER": "true"}, clear=False), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "user@example.com"}), \
         patch.object(server, "execution_store", Store()):
        response = client.get("/api/jobs/run/run-private")
        assert response.status_code == 404


def test_hosted_audit_returns_only_signed_users_runs():
    import os
    import backend.server as server

    class Store:
        def get_run_context(self, run_id):
            return {"run_owner": "user@example.com" if run_id == "mine" else "other@example.com"}

    class Audit:
        def audit_records(self, run_id=None, limit=100):
            return [{"run_id": "mine"}, {"run_id": "theirs"}]

    client = TestClient(app)
    with patch.dict(os.environ, {"RENDER": "true"}, clear=False), \
         patch.object(server, "_desktop_cookie_user", return_value={"email": "user@example.com"}), \
         patch.object(server, "job_store", Store()), \
         patch.object(server, "cice", Audit()):
        response = client.get("/api/cice/audit")
        assert response.status_code == 200
        assert response.json() == {"records": [{"run_id": "mine"}]}


def test_queue_admission_limits_nodes_and_depth():
    from core.queue.job_store import JobStore
    import os
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
        "CALDREXA_MAX_NODES_PER_RUN": "1", "CALDREXA_MAX_QUEUE_DEPTH": "1"
    }, clear=False):
        store = JobStore(f"{tmp}/jobs.db")
        store.enqueue_pipeline([{"id": "one", "data": {"config": {}}}], [], {})
        with __import__("pytest").raises(ValueError, match="queue is at"):
            store.enqueue_pipeline([{"id": "two", "data": {"config": {}}}], [], {})
        with __import__("pytest").raises(ValueError, match="node limit"):
            store.enqueue_pipeline([{"id": "a", "data": {"config": {}}}, {"id": "b", "data": {"config": {}}}], [], {})


def test_durable_logs_redact_credentials():
    from core.queue.job_store import JobStore
    with tempfile.TemporaryDirectory() as tmp:
        store = JobStore(f"{tmp}/jobs.db")
        store.enqueue_pipeline([{"id": "n", "data": {"config": {}}}], [], {})
        job = store.claim_next_job(["*"])
        store.append_log(job["job_id"], "error", "GET https://x.test?api_key=supersecret Bearer abc.def.token")
        log = store.get_run_status(job["run_id"])["jobs"][0]["logs"][0]["message"]
        assert "supersecret" not in log
        assert "abc.def.token" not in log
        assert "REDACTED" in log


def test_observability_retention_prunes_old_records():
    from core.queue.job_store import JobStore
    with tempfile.TemporaryDirectory() as tmp:
        engine = CICE(db_path=f"{tmp}/jobs.db")
        run_id = engine.submit([{"id": "n", "data": {"config": {}}}], [], {})
        engine.record_lineage(run_id, "n", {"old": True}, {"ok": True})
        with engine._connect() as db:
            db.execute("UPDATE cice_lineage SET created_at = 0")
        job = engine.job_store.claim_next_job(["*"])
        engine.job_store.append_log(job["job_id"], "info", "old")
        with engine.job_store._connect() as db:
            db.execute("UPDATE job_logs SET timestamp = 0")
        removed = engine.prune_records(retention_days=1)
        assert removed["lineage_expired"] == 1
        assert removed["logs_expired"] == 1
