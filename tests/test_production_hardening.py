# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import os
import tempfile
import threading
import unittest

from fastapi.testclient import TestClient


class TestProductionHardening(unittest.TestCase):
    def test_condition_branch_blocks_dunder_rce_and_allows_valid_expr(self):
        from core.nodes.base import ExecutionContext
        from core.nodes.pipeline_nodes import ConditionBranchNode

        node = ConditionBranchNode()
        ctx = ExecutionContext("job_cond", "run_cond", "cond_1", os.getcwd())
        ok = node.run(
            {"data": {"metrics": {"score": 0.85}}},
            {"preset": "Custom expression", "expression": "float(metrics.get('score', 0)) >= 0.7"},
            ctx,
        )
        self.assertIn("true_out", ok.outputs)
        with self.assertRaises(ValueError):
            node.run(
                {"data": {"metrics": {}}},
                {"preset": "Custom expression", "expression": "(1).__class__.__base__.__subclasses__()"},
                ctx,
            )

    def test_data_storage_sanitizes_collection_path(self):
        from core.nodes.base import ExecutionContext
        from core.nodes.pipeline_nodes import DataStorageNode, STORAGE_DIR

        node = DataStorageNode()
        ctx = ExecutionContext("job_st", "run_st", "st_1", os.getcwd())
        res = node.run(
            {"data": {"type": "FeatureCollection", "features": []}},
            {"collection": "../../evil_escape"},
            ctx,
        )
        self.assertEqual(res.status, "success")
        out_path = os.path.realpath(res.outputs["storage_path"])
        self.assertEqual(os.path.commonpath([out_path, os.path.realpath(STORAGE_DIR)]), os.path.realpath(STORAGE_DIR))

    def test_project_store_concurrent_alert_dedup_and_subdir_containment(self):
        from core.project_store import append_project_alert, load_project_alerts, get_project_subdir

        pid = "99901"
        sub = get_project_subdir(pid, "../../escape_attempt")
        self.assertTrue(os.path.basename(sub) == "escape_attempt")
        self.assertIn(pid, sub)

        errors = []

        def _push():
            try:
                for _ in range(5):
                    append_project_alert(pid, {"message": "Hazard Alert: 15 live events"})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_push) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])
        alerts = load_project_alerts(pid, limit=20)
        matching = [a for a in alerts if a.get("message") == "Hazard Alert: 15 live events"]
        self.assertEqual(len(matching), 1)

    def test_api_flow_and_webhook_reject_path_traversal(self):
        from backend.server import app

        client = TestClient(app)
        r1 = client.get("/api/flows/..%2F..%2Fetc%2Fpasswd")
        self.assertIn(r1.status_code, (400, 404))
        r2 = client.post("/api/webhooks/bad.flow!name")
        self.assertEqual(r2.status_code, 400)

    def test_cice_concurrent_repeatability_and_jobstore_batch_logs(self):
        from core.cice import CICE
        from core.queue.worker import CaldrexaWorker

        with tempfile.TemporaryDirectory(prefix="caldrexa-prod-test-") as tmp:
            db_path = os.path.join(tmp, "prod.db")
            engine = CICE(db_path=db_path)
            nodes = [
                {"id": "t1", "type": "trigger", "data": {"config": {"mode": "manual"}}},
                {"id": "c1", "type": "condition_if", "data": {"config": {"preset": "Custom expression", "expression": "1 + 1 == 2"}}},
            ]
            edges = [{"id": "e1", "source": "t1", "target": "c1", "sourceHandle": "event", "targetHandle": "data"}]
            run_ids = [engine.submit(nodes, edges, {"mode": "repeatability"}) for _ in range(10)]

            stop = threading.Event()

            def _work():
                w = CaldrexaWorker(store=engine.job_store, poll_interval=0.01)
                try:
                    while not stop.is_set():
                        if not w.run_once():
                            stop.wait(0.01)
                finally:
                    w.stop()

            workers = [threading.Thread(target=_work, daemon=True) for _ in range(3)]
            for w in workers:
                w.start()
            import time
            # Each job persists VeriGeo and lineage evidence in SQLite. Under
            # constrained CI hosts, polling every run every 50 ms can contend
            # with those writes and make this test fail its own deadline.
            deadline = time.monotonic() + 120.0
            while time.monotonic() < deadline:
                with engine.job_store._lock, engine.job_store._connect() as conn:
                    placeholders = ",".join("?" for _ in run_ids)
                    completed = conn.execute(
                        f"SELECT COUNT(*) FROM pipeline_runs WHERE run_id IN ({placeholders}) AND status = 'completed'",
                        run_ids,
                    ).fetchone()[0]
                if completed == len(run_ids):
                    break
                time.sleep(0.25)
            stop.set()
            for w in workers:
                w.join(30)

            for rid in run_ids:
                st = engine.status(rid)
                self.assertEqual(st["status"], "completed")
                cond_job = next(j for j in st["jobs"] if j["node_id"] == "c1")
                self.assertEqual(cond_job["result"]["metrics"]["condition_passed"], 1)


if __name__ == "__main__":
    unittest.main()
