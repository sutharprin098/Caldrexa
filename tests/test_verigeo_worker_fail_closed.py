# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""The background worker must reject outputs when mandatory VeriGeo fails."""

from __future__ import annotations

import os
import tempfile
from unittest.mock import patch

from core.queue.job_store import JobStore
from core.queue.worker import CaldrexaWorker


def test_worker_fails_node_when_verigeo_raises_and_does_not_log_exception_text() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = JobStore(db_path=os.path.join(tmp, "jobs.db"))
        worker = CaldrexaWorker(store=store, work_dir=os.path.join(tmp, "work"))
        code = "def run(inputs, config, ctx):\n    return {'outputs': {'result': {'value': 1}}}\n"
        run_id = store.enqueue_pipeline(
            [{
                "id": "p1",
                "type": "python_process",
                "data": {
                    "node_type": "python_process",
                    "config": {"code": code, "maxTries": 1, "retryOnFail": False},
                },
            }],
            [],
            {"project_id": "verigeo-fail-closed"},
        )

        with patch(
            "core.verigeo.runtime.VeriGeoRuntimeMiddleware.verify_and_repair_node_output",
            side_effect=RuntimeError("request Authorization Bearer do-not-log-this"),
        ):
            assert worker.run_once() is True

        status = store.get_run_status(run_id)
        assert status["status"] == "failed"
        job = status["jobs"][0]
        assert job["status"] == "failed"
        assert "VeriGeo verification could not be completed" in job["error"]
        assert "do-not-log-this" not in str(status)

