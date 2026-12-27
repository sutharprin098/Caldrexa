# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Measure CICE submission throughput against a local SQLite queue.

This is an evidence generator, not a claim that the deployment meets a target.
Run from the repository root, for example:
    python scripts/benchmark_cice.py --submissions 10,100,1000
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.cice import CICE


def graph():
    return ([{"id": "trigger", "type": "manual_trigger", "data": {"config": {}}}], [])


def run_batch(count: int, workers: int, db_path: str):
    engine = CICE(db_path=db_path)
    nodes, edges = graph()
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        ids = list(pool.map(lambda _: engine.submit(nodes, edges, {"mode": "benchmark"}), range(count)))
    elapsed = time.perf_counter() - started
    return {
        "submissions": count,
        "workers": workers,
        "elapsed_seconds": round(elapsed, 4),
        "throughput_per_second": round(count / elapsed, 2) if elapsed else 0,
        "unique_run_ids": len(set(ids)),
        "metrics": engine.metrics(),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--submissions", default="10,100,1000")
    parser.add_argument("--workers", type=int, default=min(32, (os.cpu_count() or 1) * 4))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="caldrexa-cice-benchmark-") as tmp:
        db_path = os.path.join(tmp, "benchmark.db")
        results = [run_batch(max(1, int(value)), max(1, args.workers), db_path) for value in args.submissions.split(",")]
        print(json.dumps({"engine": "cice", "results": results}, indent=2))


if __name__ == "__main__":
    main()
