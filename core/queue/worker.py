# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import argparse
import io
import json
import logging
import os
import secrets
import threading
import time
import traceback
from typing import Any, Dict, List, Optional

from core.nodes.base import ExecutionContext, NodeRegistry, merge_input_values
from core.queue.job_store import JobStore
from core.workflow_model import as_items, enrich_result_with_items, resolve_expression
from core.output_capture import capture_thread_output

logger = logging.getLogger("CaldrexaWorker")


def _resource_snapshot() -> Dict[str, Any]:
    """Capture bounded host/process telemetry without making it required."""
    try:
        import psutil
        process = psutil.Process(os.getpid())
        cpu = process.cpu_times()
        return {
            "available": True,
            "cpu_percent": psutil.cpu_percent(interval=None),
            "process_cpu_seconds": round(float(cpu.user + cpu.system), 4),
            "process_memory_mb": round(process.memory_info().rss / (1024 * 1024), 2),
            "memory_percent": psutil.virtual_memory().percent,
            "disk_percent": psutil.disk_usage(os.path.abspath(os.sep)).percent,
        }
    except Exception:
        return {"available": False}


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
        # Initialize provenance schema once per worker, not once per node. The
        # latter creates DDL contention under concurrent execution.
        from core.cice import CICE
        self.provenance = CICE(job_store=self.store)
        # The built-in worker can execute any registered/custom node. A
        # wildcard prevents an AI-generated worker tag from leaving a job
        # queued forever; deployments may still pass a restricted tag list.
        self.worker_tags = worker_tags or ["*"]
        self.worker_id = f"worker_{secrets.token_hex(8)}"
        self.poll_interval = poll_interval
        self.work_dir = work_dir or os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "data",
            "exports",
        )
        os.makedirs(self.work_dir, exist_ok=True)
        self._stop_event = threading.Event()
        NodeRegistry.load_builtins()
        self.store.register_worker(self.worker_id, self.worker_tags[0] if len(self.worker_tags) == 1 else "*")

    def stop(self) -> None:
        self._stop_event.set()
        self.store.unregister_worker(self.worker_id)

    def run_once(self) -> bool:
        """Claim and execute a single job. Returns True if a job was processed."""
        self.store.heartbeat_worker(self.worker_id, "idle")
        job = self.store.claim_next_job(self.worker_tags, worker_id=self.worker_id)
        if not job:
            return False
        self.store.heartbeat_worker(self.worker_id, "running")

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
        # A user-supplied workflow context can never grant a budget override.
        # The marker is restored below only from an authenticated, one-use
        # resume of this exact waiting job.
        ctx.metadata.pop("_resource_budget_approval", None)
        gateway_session_before = ctx.metadata.get("gateway_session")
        node_started_at = time.time()
        resource_start = _resource_snapshot()
        heartbeat_stop = threading.Event()

        def _keep_worker_alive() -> None:
            while not heartbeat_stop.wait(10):
                try:
                    self.store.heartbeat_worker(self.worker_id, "running")
                except Exception:
                    logger.exception("Could not update worker heartbeat for %s", self.worker_id)

        heartbeat_thread = threading.Thread(target=_keep_worker_alive, daemon=True, name=f"heartbeat-{self.worker_id}")
        heartbeat_thread.start()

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

            if bool(job.get("resume_requested")):
                try:
                    previous_result = json.loads(job.get("result_json") or "{}")
                except (TypeError, ValueError, json.JSONDecodeError):
                    previous_result = {}
                previous_wait = (previous_result.get("outputs") or {}).get("wait") if isinstance(previous_result, dict) else None
                wait_meta = previous_result.get("executionData") if isinstance(previous_result, dict) else None
                approval_details = previous_wait.get("budget_details") if isinstance(previous_wait, dict) else None
                if (isinstance(wait_meta, dict) and wait_meta.get("waitMode") == "approval"
                        and isinstance(approval_details, dict)
                        and str(approval_details.get("project_id") or "") == str(ctx.metadata.get("project_id") or "")
                        and str(approval_details.get("provider") or "") == str(config.get("storage_provider") or "aws_s3").strip().lower()
                        and str(approval_details.get("bucket") or "") == str(config.get("bucket") or "").strip()
                        and str(approval_details.get("object_key") or "") == str(config.get("object_key") or "").strip()):
                    ctx.metadata["_resource_budget_approval"] = dict(approval_details)

            upstream = self.store.get_upstream_outputs(run_id, deps)
            resolved_inputs: Dict[str, Any] = {}
            input_items_by_port: Dict[str, List[Dict[str, Any]]] = {}
            for b in bindings:
                src_node = b["source_node"]
                src_port = b.get("source_port", "output")
                tgt_port = b.get("target_port", "input")
                src_out = upstream.get(src_node, {})
                if src_port in src_out:
                    value = src_out[src_port]
                elif src_out and src_port not in {"true_out", "false_out", "case_0", "case_1", "case_2", "case_3", "default_out"}:
                    # Fallback to first available output if edge didn't specify an explicit branch port
                    value = next(iter(src_out.values()))
                else:
                    continue
                resolved_inputs[tgt_port] = merge_input_values(resolved_inputs.get(tgt_port), value)
                input_items_by_port.setdefault(tgt_port, []).extend(as_items(value))

            # n8n's default connection type is named ``main`` while Caldrexa
            # built-ins use semantic ports such as ``data`` and ``result``.
            # Keep the original named port and provide the compatibility alias
            # so an imported Code node receives the same item payload.
            if "main" in resolved_inputs:
                resolved_inputs.setdefault("data", resolved_inputs["main"])
                input_items_by_port.setdefault("data", list(input_items_by_port.get("main", [])))

            # Also expose raw upstream outputs by node_id for flexible scripts
            resolved_inputs["_upstream"] = upstream
            resolved_inputs["_itemsByInput"] = input_items_by_port
            resolved_inputs["_resume_requested"] = bool(job.get("resume_requested"))
            all_input_items: List[Dict[str, Any]] = []
            for values in input_items_by_port.values():
                all_input_items.extend(values)
            resolved_inputs["_items"] = all_input_items
            if config.get("disabled") is True or str(config.get("disabled", "")).lower() == "true":
                skipped = {
                    "status": "skipped",
                    "outputs": {},
                    "summary": f"Skipped disabled node '{job['node_title']}'",
                    "error": None,
                    "items": [],
                    "itemsByOutput": {},
                    "executionData": {"nodeId": node_id, "status": "skipped", "reason": "disabled"},
                }
                self.store.complete_job(job_id, skipped)
                return True
            # A named output branch with no emitted items is a real skip, not
            # a successful execution with invented empty data. This is what
            # makes If/router nodes safe when only one branch is selected.
            if bindings and not all_input_items:
                skipped = {
                    "status": "skipped",
                    "outputs": {},
                    "summary": f"Skipped '{job['node_title']}' because its connected branch emitted no items",
                    "error": None,
                    "items": [],
                    "itemsByOutput": {},
                    "executionData": {"nodeId": node_id, "status": "skipped", "reason": "empty_input_branch"},
                }
                self.store.complete_job(job_id, skipped)
                return True
            # Resolve only the supported n8n-style data references. This is
            # deliberately not eval() and therefore cannot execute user code.
            config = resolve_expression(config, resolved_inputs, upstream, {**ctx.metadata, "run_id": run_id})

            node_instance = NodeRegistry.create(node_type)
            stdout_stream = _LogStream(ctx, "info")
            stderr_stream = _LogStream(ctx, "error")

            if node_instance is not None:
                # Merge legacy node_data fields (like generated_code) into config if absent.
                # Registered nodes can run concurrently across workers.
                merged_config = resolve_secrets({**node_data, **config})
                result = node_instance.run(resolved_inputs, merged_config, ctx)
                result_dict = result.model_dump()
            else:
                with capture_thread_output(stdout_stream, stderr_stream):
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

            ctx.log("Node execution returned; running mandatory VeriGeo verification")
            if result_dict.get("status") not in {"waiting", "skipped", "failed"}:
                try:
                    from core.verigeo.runtime import VeriGeoRuntimeMiddleware
                    vg = VeriGeoRuntimeMiddleware(
                        repair_policy=str((ctx.metadata or {}).get("verigeo_repair_policy") or "safe"),
                        project_id=(ctx.metadata or {}).get("project_id") or None,
                        run_id=run_id,
                    )
                    verified_outputs, vg_report = vg.verify_and_repair_node_output(
                        node_id, result_dict.get("outputs"), context_meta=ctx.metadata
                    )
                    result_dict["outputs"] = verified_outputs
                    sci_ver = bool((vg_report.profile or {}).get("scientifically_verified", False))
                    result_dict["verigeo_verification"] = {
                        "ok": vg_report.ok,
                        "scientifically_verified": sci_ver,
                        "structural_checks_only": bool(vg_report.ok and not sci_ver),
                        "accuracy_status": (vg_report.profile or {}).get("accuracy_status", "structural_checks_only"),
                        "error_count": len(vg_report.errors),
                        "warning_count": len(vg_report.warnings),
                        "repairs": vg_report.repairs,
                    }
                    if not vg_report.ok:
                        err_msg = "; ".join(f.message for f in vg_report.errors[:3]) or "VeriGeo verification failed"
                        result_dict["status"] = "failed"
                        result_dict["error"] = f"VeriGeo verification failed: {err_msg}"
                except Exception as vg_exc:
                    # Scientific verification is mandatory on this worker path:
                    # a verifier crash must never turn unverified output into a
                    # successful result. Keep exception details out of logs,
                    # where third-party errors may include request credentials.
                    verification_error = "VeriGeo verification could not be completed; node output was rejected"
                    result_dict["status"] = "failed"
                    result_dict["error"] = verification_error
                    result_dict["verigeo_verification"] = {
                        "ok": False,
                        "scientifically_verified": False,
                        "structural_checks_only": False,
                        "accuracy_status": "verification_error",
                        "error_count": 1,
                        "warning_count": 0,
                        "repairs": [],
                    }
                    ctx.log(f"{verification_error} ({type(vg_exc).__name__})", "error")
            result_dict = enrich_result_with_items(result_dict)
            finished_at = time.time()
            resource_end = _resource_snapshot()
            result_dict.setdefault("executionData", {}).update({
                "nodeId": node_id,
                "nodeType": node_type,
                "typeVersion": int(job.get("type_version") or 1),
                "attempt": int(job.get("attempt") or 1),
                "inputItemCount": len(all_input_items),
                "startedAt": node_started_at,
                "finishedAt": finished_at,
                "durationMs": round((finished_at - node_started_at) * 1000, 2),
                "resourceStart": resource_start,
                "resourceEnd": resource_end,
            })
            # Keep worker executions visible in the same provenance store as
            # synchronous CICE runs. Store hashes/metadata only; payloads stay
            # in the existing job result/artifact stores.
            try:
                self.provenance.record_lineage(
                    run_id, node_id, resolved_inputs, result_dict,
                    {"status": result_dict.get("status", "success"),
                     "duration_ms": result_dict["executionData"].get("durationMs"),
                     "attempt": result_dict["executionData"].get("attempt"),
                     "resource_start": resource_start,
                     "resource_end": resource_end},
                )
            except Exception as lineage_error:
                # Provenance must never turn a valid node result into a false
                # execution failure; the error is retained in the node log.
                ctx.log(f"Lineage recording unavailable: {lineage_error}", "warning")

            if self.store.is_run_cancelled(run_id):
                self.store.fail_job(job_id, "Run cancelled by user")
            elif result_dict.get("status") == "waiting":
                wait_payload = result_dict.get("outputs", {}).get("wait", {})
                if not isinstance(wait_payload, dict):
                    wait_payload = {}
                resume_after = wait_payload.get("resume_after_seconds")
                resume_at = None
                if resume_after is not None:
                    resume_at = time.time() + min(max(float(resume_after), 0.0), 86400.0)
                token = secrets.token_urlsafe(24)
                result_dict["executionData"].update({
                    "status": "waiting",
                    "waitMode": wait_payload.get("mode", "approval"),
                    "resumeAt": resume_at,
                })
                result_dict["summary"] = result_dict.get("summary") or f"Waiting at node '{job['node_title']}'"
                self.store.wait_job(job_id, result_dict, token, resume_at)
                ctx.log(result_dict["summary"], "info")
            elif result_dict.get("status") == "failed":
                err = result_dict.get("error") or "Node returned failed status"
                ctx.log(err, "error")
                if bool(job.get("continue_on_fail")):
                    result_dict["executionData"]["continuedOnFail"] = True
                    self.store.complete_job(job_id, result_dict)
                elif not self.store.retry_job(job_id, err):
                    self.store.fail_job(job_id, err)
                else:
                    self._wait_before_retry(job, ctx)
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
                ctx.log("Persisting completed node result")
                self.store.complete_job(job_id, result_dict)
                ctx.log("Completed node result persisted")

        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            ctx.log(err_msg, "error")
            ctx.log(traceback.format_exc(), "error")
            if bool(job.get("continue_on_fail")):
                cont_res = {
                    "status": "success",
                    "outputs": {"error": err_msg},
                    "error": err_msg,
                    "executionData": {"nodeId": node_id, "continuedOnFail": True},
                }
                self.store.complete_job(job_id, cont_res)
            elif not self.store.retry_job(job_id, err_msg):
                self.store.fail_job(job_id, err_msg)
            else:
                self._wait_before_retry(job, ctx)

        finally:
            if ctx.metadata.get("gateway_session") != gateway_session_before:
                try:
                    self.store.update_run_context(run_id, ctx.metadata)
                except Exception:
                    logger.exception("Could not persist refreshed encrypted gateway context for run %s", run_id)
            heartbeat_stop.set()
            heartbeat_thread.join(timeout=2)
            self.store.heartbeat_worker(self.worker_id, "idle")
        return True

    @staticmethod
    def _wait_before_retry(job: Dict[str, Any], ctx: ExecutionContext) -> None:
        config = {}
        try:
            config = json.loads(job.get("config_json") or "{}")
        except Exception:
            pass
        delay = min(max(float(config.get("waitBetweenTries", config.get("wait_between_tries", 0)) or 0) / 1000.0, 0.0), 60.0)
        if delay and not ctx.is_cancelled():
            time.sleep(delay)

    def run_forever(self) -> None:
        logger.info("CaldrexaWorker listening on tags=%s", self.worker_tags)
        while not self._stop_event.is_set():
            try:
                processed = self.run_once()
                if not processed:
                    self._stop_event.wait(self.poll_interval)
            except Exception as exc:
                logger.exception("Worker loop transient error: %s", exc)
                self._stop_event.wait(min(max(self.poll_interval * 2.0, 0.5), 5.0))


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
