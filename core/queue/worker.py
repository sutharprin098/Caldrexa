# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import argparse
import io
import json
import logging
import os
import sys
import threading
import time
import traceback
from contextlib import redirect_stderr, redirect_stdout
from typing import Any, Dict, List, Optional

from core.nodes.base import ExecutionContext, NodeRegistry, merge_input_values
from core.queue.job_store import JobStore

logger = logging.getLogger("CaldrexaWorker")


class _LogStream(io.TextIOBase):
    def __init__(self, ctx: ExecutionContext, level: str = "info"):
        self.ctx = ctx
        self.level = level

    def write(self, s: str) -> int:
        if s and s.strip():
            for line in s.splitlines():
                if line.strip():
                    self.ctx.log(line, self.level)
        return len(s)


class CaldrexaWorker:
    """Pulls queued jobs from JobStore and executes registered BaseNodes."""

    def __init__(
        self,
        store: Optional[JobStore] = None,
        worker_tags: Optional[List[str]] = None,
        poll_interval: float = 0.25,
        work_dir: Optional[str] = None,
    ):
        self.store = store or JobStore()
        # The built-in worker can execute any registered/custom node. A
        # wildcard prevents an AI-generated worker tag from leaving a job
        # queued forever; deployments may still pass a restricted tag list.
        self.worker_tags = worker_tags or ["*"]
        self.poll_interval = poll_interval
        self.work_dir = work_dir or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "data",
            "exports",
        )
        os.makedirs(self.work_dir, exist_ok=True)
        self._stop_event = threading.Event()
        NodeRegistry.load_builtins()

    def stop(self) -> None:
        self._stop_event.set()

    def run_once(self) -> bool:
        """Claim and execute a single job. Returns True if a job was processed."""
        job = self.store.claim_next_job(self.worker_tags)
        if not job:
            return False

        job_id = job["job_id"]
        run_id = job["run_id"]
        node_id = job["node_id"]
        node_type = job["node_type"]

        ctx = ExecutionContext(
            job_id=job_id,
            run_id=run_id,
            node_id=node_id,
            work_dir=self.work_dir,
            log_fn=lambda lvl, msg: self.store.append_log(job_id, lvl, msg),
            cancel_check=lambda: self._stop_event.is_set() or self.store.is_run_cancelled(run_id),
            metadata=self.store.get_run_context(run_id),
        )

        try:
            if self.store.is_run_cancelled(run_id):
                self.store.fail_job(job_id, "Run cancelled before node execution")
                return True
            ctx.log(f"Starting node '{job['node_title']}' ({node_type})")
            deps = json.loads(job["dependencies_json"])
            bindings = json.loads(job["input_bindings_json"])
            config = json.loads(job["config_json"])
            node_data = json.loads(job["node_data_json"])
            # Resolve encrypted {{SECRET_NAME}} references at the last possible
            # moment, so saved workflows never contain plaintext credentials.
            from core.secrets_vault import resolve_secrets
            config = resolve_secrets(config)

            upstream = self.store.get_upstream_outputs(run_id, deps)
            resolved_inputs: Dict[str, Any] = {}
            for b in bindings:
                src_node = b["source_node"]
                src_port = b.get("source_port", "output")
                tgt_port = b.get("target_port", "input")
                src_out = upstream.get(src_node, {})
                if src_port in src_out:
                    value = src_out[src_port]
                elif src_out:
                    # Fallback to first available output if edge didn't specify exact handle
                    value = next(iter(src_out.values()))
                else:
                    continue
                resolved_inputs[tgt_port] = merge_input_values(resolved_inputs.get(tgt_port), value)

            # Also expose raw upstream outputs by node_id for flexible scripts
            resolved_inputs["_upstream"] = upstream

            node_instance = NodeRegistry.create(node_type)
            stdout_stream = _LogStream(ctx, "info")
            stderr_stream = _LogStream(ctx, "error")

            with redirect_stdout(stdout_stream), redirect_stderr(stderr_stream):
                if node_instance is not None:
                    # Merge legacy node_data fields (like generated_code) into config if absent
                    merged_config = resolve_secrets({**node_data, **config})
                    result = node_instance.run(resolved_inputs, merged_config, ctx)
                    result_dict = result.model_dump()
                else:
                    # Fallback to DynamicCompilerEngine for legacy/autonomous nodes
                    from core.dynamic_compiler import DynamicCompilerEngine

                    compiler = DynamicCompilerEngine()
                    py_code = node_data.get("generated_code")
                    if not py_code:
                        synth = compiler.synthesize_autonomous_node(job["node_title"])
                        py_code = synth["generated_code"]
                    exec_res = compiler.execute_custom_code(
                        python_code=py_code,
                        runtime_inputs=resolved_inputs,
                        user_files=node_data.get("user_files", []),
                        config=config,
                    )
                    if exec_res.get("status") != "success":
                        raise RuntimeError(exec_res.get("error", "Legacy node execution failed"))
                    raw_res = exec_res.get("result", {})
                    result_dict = {
                        "status": "success",
                        "outputs": {"output": raw_res},
                        "preview": raw_res.get("preview") if isinstance(raw_res, dict) else None,
                        "metrics": raw_res.get("metrics", {}) if isinstance(raw_res, dict) else {},
                        "summary": raw_res.get("summary", f"Completed {job['node_title']}") if isinstance(raw_res, dict) else "",
                        "error": None,
                    }

            if self.store.is_run_cancelled(run_id):
                self.store.fail_job(job_id, "Run cancelled by user")
            elif result_dict.get("status") == "failed":
                err = result_dict.get("error") or "Node returned failed status"
                ctx.log(err, "error")
                self.store.fail_job(job_id, err)
            else:
                ctx.log(result_dict.get("summary") or f"Completed node '{job['node_title']}'")
                alert_payload = result_dict.get("outputs", {}).get("alert")
                if isinstance(alert_payload, dict) and alert_payload.get("triggered"):
                    self.store.record_alert(
                        run_id=run_id,
                        node_id=node_id,
                        message=alert_payload.get("message", "Alert triggered"),
                        metric_key=alert_payload.get("metric"),
                        metric_value=alert_payload.get("value"),
                    )
                self.store.complete_job(job_id, result_dict)

        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            ctx.log(err_msg, "error")
            ctx.log(traceback.format_exc(), "error")
            self.store.fail_job(job_id, err_msg)

        return True

    def run_forever(self) -> None:
        logger.info("CaldrexaWorker listening on tags=%s", self.worker_tags)
        while not self._stop_event.is_set():
            processed = self.run_once()
            if not processed:
                self._stop_event.wait(self.poll_interval)


def start_background_worker(
    store: Optional[JobStore] = None,
    worker_tags: Optional[List[str]] = None,
) -> CaldrexaWorker:
    worker = CaldrexaWorker(store=store, worker_tags=worker_tags)
    t = threading.Thread(target=worker.run_forever, daemon=True, name="CaldrexaWorkerThread")
    t.start()
    return worker


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Caldrexa Standalone Worker")
    parser.add_argument("--tags", default="default,gis,gpu", help="Comma-separated worker tags")
    args = parser.parse_args()
    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    CaldrexaWorker(worker_tags=tags).run_forever()
