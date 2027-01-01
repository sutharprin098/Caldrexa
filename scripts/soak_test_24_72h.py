# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Unattended 24-72 hour continuous soak-testing harness for Caldrexa production deployments."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.pipeline_engine import CaldrexaPipelineExecutor


def main() -> int:
    parser = argparse.ArgumentParser(description="Run unattended 24-72h Caldrexa soak test.")
    parser.add_argument("--hours", type=float, default=24.0, help="Duration in hours (e.g. 24 or 72)")
    parser.add_argument("--interval-seconds", type=float, default=60.0, help="Delay between soak cycles")
    parser.add_argument("--out", type=str, default=str(ROOT / "docs" / "validation_artifacts" / "soak_report.jsonl"))
    args = parser.parse_args()

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    proc = psutil.Process(os.getpid())
    executor = CaldrexaPipelineExecutor()
    nodes = [
        {"id": "t", "type": "trigger", "data": {"config": {}}},
        {"id": "p", "type": "python_process", "data": {"config": {"code": "def run(i,c,ctx): return {'outputs':{'result':{'metrics':{'ok':1}}},'metrics':{'ok':1}}"}}},
    ]
    edges = [{"source": "t", "target": "p", "sourceHandle": "event", "targetHandle": "data"}]

    deadline = time.monotonic() + args.hours * 3600.0
    cycle = 0
    failures = 0
    while time.monotonic() < deadline:
        cycle += 1
        t0 = time.monotonic()
        res = executor.execute_graph(nodes, edges, context={"verify_verigeo": True})
        ok = res.get("status") == "success"
        failure_details = None
        if not ok:
            failures += 1
            failure_details = {
                "status": str(res.get("status") or "unknown"),
                "error": str(res.get("error") or res.get("message") or "")[:1000],
                "failed_nodes": [
                    {
                        "node_id": str(item.get("node_id") or ""),
                        "status": str(item.get("status") or ""),
                        "summary": str(item.get("summary") or item.get("error") or "")[:500],
                    }
                    for item in (res.get("logs") or [])
                    if isinstance(item, dict) and item.get("status") not in {"completed", "success"}
                ][:10],
            }
        record = {
            "cycle": cycle,
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "ok": ok,
            "duration_s": round(time.monotonic() - t0, 3),
            "rss_mb": round(proc.memory_info().rss / (1024 * 1024), 2),
            "cumulative_failures": failures,
        }
        if failure_details is not None:
            record["failure_details"] = failure_details
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        time.sleep(max(1.0, args.interval_seconds))
    print(f"Soak test finished: cycles={cycle}, failures={failures}, log={out_path}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
