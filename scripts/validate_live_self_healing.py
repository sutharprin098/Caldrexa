# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Run one live FreeLLMAPI self-healing and isolated Processing-node smoke check."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from core.freellmapi_client import FreeLLMAPIClient
from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import ProcessingNode
from core.self_healing import AutonomousSelfHealer, reset_healing_fingerprints


def run_live_smoke(output_path: Path) -> dict:
    client = FreeLLMAPIClient()
    endpoint = urlparse(client._base_url())
    if not client.is_configured():
        raise RuntimeError("FreeLLMAPI is not configured.")
    if endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError("Live self-healing smoke is restricted to the configured loopback FreeLLMAPI gateway.")

    project_id = "live_repair_smoke_20270102"
    reset_healing_fingerprints(project_id)
    payload = {"rows": [{"id": "r1"}, {"id": "r2"}], "metrics": {"source_count": 2}}
    nodes = [
        {"id": "data", "type": "data", "data": {"title": "Input rows", "config": {"adapter": "catalog", "source": "usgs_feeds", "collection": "all_day"}}},
        {"id": "process", "type": "processing", "data": {"title": "Count input rows", "config": {
            "engine": "python",
            "scientific_mode": False,
            "timeout_seconds": 10,
            "code": "def run(inputs, config, ctx):\n    count = len(rows)\n    return {'outputs': {'result': {'metrics': {'row_count': count}}}}\n",
        }}},
        {"id": "alert", "type": "alert", "data": {"title": "Keep the user alert", "config": {
            "condition": "gte", "metric_key": "row_count", "threshold": 4.5,
        }}},
    ]
    edges = [
        {"source": "data", "target": "process", "sourceHandle": "data", "targetHandle": "data"},
        {"source": "process", "target": "alert", "sourceHandle": "result", "targetHandle": "data"},
    ]
    started = datetime.now(timezone.utc)
    start_perf = time.perf_counter()
    repair = AutonomousSelfHealer(ai_router=client).diagnose_and_repair(
        project_id=project_id,
        nodes=nodes,
        edges=edges,
        failed_jobs=[{
            "node_id": "process",
            "error": "NameError: name 'rows' is not defined",
            "logs": [{"level": "error", "message": "NameError while reading the upstream row collection."}],
        }],
        objective="Count the rows actually present in the incoming data and return metrics.row_count. Do not hardcode the result or change the downstream alert threshold.",
        inline_results={"data": payload},
    )
    repaired_node = next((node for node in repair.get("nodes", []) if node.get("id") == "process"), None)
    execution = None
    if repair.get("status") == "fixed" and repaired_node:
        with tempfile.TemporaryDirectory(prefix="caldrexa-live-repair-") as work_dir:
            execution = ProcessingNode().run(
                {"data": payload},
                repaired_node.get("data", {}).get("config", {}),
                ExecutionContext(run_id="live-repair", job_id="live-repair", node_id="process", work_dir=work_dir),
            )

    metric = None
    if execution and execution.status == "success":
        output = execution.outputs.get("result") or {}
        metric = (output.get("metrics") or {}).get("row_count") if isinstance(output, dict) else None
    alert = next((node for node in repair.get("nodes", []) if node.get("id") == "alert"), None)
    preserved_alert = bool(alert and alert.get("data", {}).get("config", {}).get("threshold") == 4.5)
    passed = repair.get("status") == "fixed" and execution is not None and execution.status == "success" and metric == len(payload["rows"]) and preserved_alert
    evidence = {
        "started_utc": started.isoformat(),
        "provider": "freellmapi",
        "gateway_scope": "loopback only",
        "model": client._model(),
        "ai_synthesis_calls": 1,
        "duration_seconds": round(time.perf_counter() - start_perf, 3),
        "repair_status": repair.get("status"),
        "root_causes": [cause.get("category") for cause in repair.get("root_causes", []) if isinstance(cause, dict)],
        "processing_execution_status": execution.status if execution else None,
        "actual_rows": len(payload["rows"]),
        "returned_row_count": metric,
        "alert_threshold_preserved": preserved_alert,
        "passed": passed,
        "cost": "Unknown; the local FreeLLMAPI gateway did not expose usage or cost metadata.",
        "limitations": ["This is one smoke case, not a representative repair success-rate benchmark."],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/validation_artifacts/live_self_healing_e2e_2027_01_02.json"),
    )
    args = parser.parse_args()
    try:
        result = run_live_smoke(args.output)
    except Exception as exc:
        print(json.dumps({"passed": False, "error_type": type(exc).__name__}, indent=2))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
