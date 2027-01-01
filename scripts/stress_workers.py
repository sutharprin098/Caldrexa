# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Measure end-to-end local queue execution with real CICE workers."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.cice import CICE
from core.queue.worker import CaldrexaWorker


def run_batch(submissions: int, worker_count: int, db_path: str, timeout: float):
    engine = CICE(db_path=db_path)
    nodes = [{"id": "trigger", "type": "trigger", "data": {"config": {"mode": "manual"}}}]
    run_ids = [engine.submit(nodes, [], {"mode": "stress"}) for _ in range(submissions)]
    stop = threading.Event()
    started = time.perf_counter()

    def worker_loop():
        worker = CaldrexaWorker(store=engine.job_store, poll_interval=0.01)
        try:
            while not stop.is_set() and time.perf_counter() - started < timeout:
                worker.run_once()
        finally:
            worker.stop()

    threads = [threading.Thread(target=worker_loop, daemon=True) for _ in range(max(1, worker_count))]
    for thread in threads: thread.start()
    deadline = started + timeout
    while time.perf_counter() < deadline:
        with engine.job_store._connect() as conn:
            unfinished_count = conn.execute("SELECT COUNT(*) FROM pipeline_runs WHERE status NOT IN ('completed','failed','cancelled')").fetchone()[0]
        if unfinished_count == 0:
            stop.set()
            break
        time.sleep(0.05)
    stop.set()
    for thread in threads: thread.join(5)
    elapsed = time.perf_counter() - started
    with engine.job_store._connect() as conn:
        rows = conn.execute("SELECT status, COUNT(*) FROM pipeline_runs GROUP BY status").fetchall()
    status_counts = {status: count for status, count in rows}
    statuses = [status for status, count in rows for _ in range(count)]
    return {
        "submissions": submissions,
        "workers": worker_count,
        "elapsed_seconds": round(elapsed, 4),
        "completed": statuses.count("completed"),
        "failed": statuses.count("failed"),
        "unfinished": sum(status not in {"completed", "failed", "cancelled"} for status in statuses),
        "throughput_per_second": round(submissions / elapsed, 2) if elapsed else 0,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--submissions", default="10,100")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=120)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="caldrexa-worker-stress-") as tmp:
        result = []
        for index, value in enumerate(args.submissions.split(","), start=1):
            # Keep each batch isolated so its completion counts describe only
            # the submissions reported on that result row.
            db = os.path.join(tmp, f"jobs-{index}.db")
            result.append(run_batch(max(1, int(value)), args.workers, db, args.timeout))
        print(json.dumps({"engine": "cice", "mode": "end_to_end_worker_execution", "results": result}, indent=2))


if __name__ == "__main__":
    main()
