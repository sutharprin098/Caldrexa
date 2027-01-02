# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Unified n8n-style DAG workflow executor with parallel wave execution,
expression resolution, branch skipping, continueOnFail, retry backoff,
per-item loop support, and VeriGeo scientific verification hooks.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Set, Tuple

from core.dynamic_compiler import DynamicCompilerEngine

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CaldrexaEngine")

_CONDITIONAL_PORTS = {"true_out", "false_out", "case_0", "case_1", "case_2", "case_3", "default_out"}


class CaldrexaPipelineExecutor:
    def __init__(self):
        self.compiler = DynamicCompilerEngine()

    def execute_graph(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        context = dict(context or {})
        from core.queue.job_store import JobStore
        from core.secrets_vault import resolve_secrets
        from core.workflow_model import (
            enrich_result_with_items,
            normalize_workflow,
            resolve_expression,
        )

        # Preserve explicit validation error when an agent/strict caller checks raw unregistered nodes
        agent_strict = str(context.get("mode", "")).lower() in {"ai", "agent", "autonomous"}
        if agent_strict:
            from core.nodes.base import NodeRegistry
            from core.workflow_model import LEGACY_NODE_TYPE_MAP
            NodeRegistry.load_builtins()
            for raw_n in nodes:
                rt = str((raw_n or {}).get("type") or ((raw_n or {}).get("data") or {}).get("node_type") or "")
                mapped = LEGACY_NODE_TYPE_MAP.get(rt, rt)
                if NodeRegistry.get(mapped) is None:
                    message = f"Unregistered node type '{rt}' cannot execute in autonomous mode."
                    return {
                        "status": "failed",
                        "error": message,
                        "results": {},
                        "logs": [{"node_id": str((raw_n or {}).get("id") or ""), "status": "failed", "error": message}],
                        "duration_ms": 0.0,
                    }

        nodes, edges = normalize_workflow(nodes, edges, context.get("connections"))
        JobStore.validate_pipeline(nodes, edges)
        context.setdefault("run_id", uuid.uuid4().hex)
        cancel_check = context.get("cancel_check")
        max_retries = max(0, int(context.get("max_retries", 0) or 0))
        max_workers = max(1, min(int(context.get("max_parallel_workers", 4) or 4), 16))
        # Scientific verification is mandatory on every pipeline execution path.

        node_map = {n["id"]: n for n in nodes}
        node_titles = {
            str((n.get("data") or {}).get("title") or n.get("name") or n["id"]): n["id"]
            for n in nodes
        }
        context["node_titles"] = node_titles

        results: Dict[str, Any] = {}
        skipped_nodes: Set[str] = set()
        verification_reports: Dict[str, Any] = {}
        execution_logs: List[Dict[str, Any]] = []
        logs_lock = threading.Lock()
        start_time = time.time()

        waves = self._topological_waves(nodes, edges)
        failed = False
        waiting = False

        def _execute_single(node_id: str) -> Tuple[str, Dict[str, Any], Optional[Any], bool, bool, Optional[Dict[str, Any]]]:
            if callable(cancel_check) and cancel_check():
                return node_id, {"node_id": node_id, "status": "cancelled", "timestamp": time.strftime("%H:%M:%S")}, None, True, False, None
            node = node_map.get(node_id)
            if not node:
                return node_id, {"node_id": node_id, "status": "skipped", "timestamp": time.strftime("%H:%M:%S")}, None, False, False, None

            node_data = node.get("data", {}) or {}
            node_title = node_data.get("title") or node_data.get("label") or node.get("type", "Custom Node")
            if node.get("disabled") or node_data.get("disabled"):
                skipped_nodes.add(node_id)
                return node_id, {"node_id": node_id, "node_title": node_title, "status": "skipped", "summary": "Node disabled", "timestamp": time.strftime("%H:%M:%S")}, None, False, False, None

            incoming = [e for e in edges if e.get("target") == node_id]
            input_data, has_active_binding = self._gather_inputs(node_id, incoming, results, skipped_nodes, context)
            if incoming and not has_active_binding:
                skipped_nodes.add(node_id)
                return node_id, {"node_id": node_id, "node_title": node_title, "status": "skipped", "summary": "Skipped inactive conditional branch", "timestamp": time.strftime("%H:%M:%S")}, None, False, False, None

            node_config = resolve_secrets(dict(node_data.get("config") or {}))
            node_config = resolve_expression(node_config, input_data, results, context)

            log_entry: Dict[str, Any] = {
                "node_id": node_id,
                "node_title": node_title,
                "status": "running",
                "timestamp": time.strftime("%H:%M:%S"),
            }
            continue_on_fail = bool(node_config.get("continueOnFail", node_config.get("continue_on_fail", False)))
            wait_ms = max(0, min(int(node_config.get("waitBetweenTries", node_config.get("wait_between_tries", 0)) or 0), 30000))
            default_tries = context.get("max_tries", max_retries + 1)
            max_tries = max(1, int(node_config.get("maxTries", node_config.get("max_tries", default_tries)) or 1))
            if not node_config.get("retryOnFail", node_config.get("retry_on_fail", True)):
                max_tries = 1

            node_output = None
            node_failed = False
            node_waiting = False
            vr_dict: Optional[Dict[str, Any]] = None

            for attempt in range(max_tries):
                if attempt:
                    if callable(cancel_check) and cancel_check():
                        log_entry["status"] = "cancelled"
                        node_failed = True
                        break
                    if wait_ms:
                        time.sleep(wait_ms / 1000.0)
                    log_entry.setdefault("retries", []).append(attempt)
                try:
                    node_output = self._run_node_once(node, input_data, node_config, context, log_entry)
                    if isinstance(node_output, dict) and node_output.pop("__caldrexa_waiting__", False):
                        log_entry["status"] = "waiting"
                        node_waiting = True
                    elif isinstance(node_output, dict) and node_output.pop("__caldrexa_skipped__", False):
                        log_entry["status"] = "skipped"
                        skipped_nodes.add(node_id)
                    else:
                        from core.verigeo.runtime import VeriGeoRuntimeMiddleware
                        verifier = VeriGeoRuntimeMiddleware(
                            repair_policy=str(context.get("verigeo_repair_policy") or "safe"),
                            project_id=context.get("project_id"),
                            run_id=context["run_id"],
                        )
                        node_output, vr = verifier.verify_and_repair_node_output(
                            node_id, node_output, context_meta=context
                        )
                        vr_dict = vr.to_dict()
                        log_entry["verigeo"] = {
                            "ok": vr.ok,
                            "errors": len(vr.errors),
                            "warnings": len(vr.warnings),
                            "repairs": len(vr.repairs),
                        }
                        if not vr.ok:
                            raise RuntimeError(
                                "VeriGeo scientific verification failed: "
                                + "; ".join(f.message for f in vr.errors[:3])
                            )
                        if isinstance(node_output, dict):
                            enriched = enrich_result_with_items({"outputs": node_output})
                            log_entry.setdefault("executionData", enriched.get("executionData"))
                        log_entry["status"] = "completed"
                    break
                except Exception as exc:
                    if attempt + 1 == max_tries:
                        if continue_on_fail:
                            logger.warning("Node %s (%s) failed with continueOnFail: %s", node_id, node_title, exc)
                            log_entry.update(status="completed", warning=str(exc), continued_on_fail=True)
                            node_output = {"error": str(exc), "continued_on_fail": True}
                        else:
                            logger.error("Error executing node %s (%s): %s", node_id, node_title, exc)
                            log_entry.update(status="failed", error=str(exc))
                            node_output = {"error": str(exc)}
                            node_failed = True
            return node_id, log_entry, node_output, node_failed, node_waiting, vr_dict

        for wave in waves:
            if failed or waiting:
                break
            if len(wave) == 1 or max_workers == 1:
                for nid in wave:
                    n_id, entry, out, n_fail, n_wait, vr_d = _execute_single(nid)
                    execution_logs.append(entry)
                    if out is not None:
                        results[n_id] = out
                    if vr_d is not None:
                        verification_reports[n_id] = vr_d
                    if n_fail:
                        failed = True
                    if n_wait:
                        waiting = True
                    if entry.get("status") == "cancelled" or waiting or failed:
                        break
            else:
                with ThreadPoolExecutor(max_workers=min(max_workers, len(wave)), thread_name_prefix="clx-wave") as pool:
                    futures = {pool.submit(_execute_single, nid): nid for nid in wave}
                    for fut in as_completed(futures):
                        n_id, entry, out, n_fail, n_wait, vr_d = fut.result()
                        with logs_lock:
                            execution_logs.append(entry)
                            if out is not None:
                                results[n_id] = out
                            if vr_d is not None:
                                verification_reports[n_id] = vr_d
                            if n_fail:
                                failed = True
                            if n_wait:
                                waiting = True

        total_time = round(time.time() - start_time, 2)
        execution_result: Dict[str, Any] = {
            "status": "failed" if failed else ("waiting" if waiting else "success"),
            "execution_time_seconds": total_time,
            "logs": execution_logs,
            "results": results,
        }
        if verification_reports:
            execution_result["verigeo_reports"] = verification_reports

        if failed and context.get("auto_repair"):
            attempts = max(0, min(int(context.get("repair_attempts", 2) or 0), 3))
            if attempts:
                try:
                    from core.self_healing import AutonomousSelfHealer
                    failed_jobs = [
                        {
                            "node_id": log.get("node_id"),
                            "error": log.get("error"),
                            "logs": log.get("logs") or [],
                        }
                        for log in execution_logs
                        if log.get("status") == "failed"
                    ]
                    healer = AutonomousSelfHealer()
                    heal_res = healer.diagnose_and_repair(
                        project_id=str(context.get("project_id") or "sync"),
                        nodes=nodes,
                        edges=edges,
                        failed_jobs=failed_jobs,
                        objective=str(context.get("objective") or context.get("prompt") or ""),
                        inline_results=results,
                    )
                    if heal_res.get("status") == "fixed" and heal_res.get("can_retry"):
                        repaired_context = dict(context)
                        repaired_context["repair_attempts"] = attempts - 1
                        repaired = self.execute_graph(heal_res["nodes"], heal_res["edges"], repaired_context)
                        return {
                            **repaired,
                            "repaired_nodes": heal_res["nodes"],
                            "repaired_edges": heal_res["edges"],
                            "repair": {
                                "attempted": True,
                                "status": "fixed",
                                "fixes": heal_res.get("fixes", []),
                                "root_causes": heal_res.get("root_causes", []),
                                "initial": execution_result,
                            },
                        }
                    execution_result["repair"] = {
                        "attempted": True,
                        "status": heal_res.get("status", "unchanged"),
                        "root_causes": heal_res.get("root_causes", []),
                        "guidance": heal_res.get("guidance"),
                    }
                except Exception as repair_exc:
                    execution_result["repair"] = {"attempted": True, "status": "failed", "error": str(repair_exc)}
        return execution_result

    def _run_node_once(self, node, input_data, node_config, context, log_entry):
        node_id = node["id"]
        node_data = node.get("data", {})
        node_title = log_entry["node_title"]
        py_code = node_data.get("generated_code")
        from core.nodes.base import ExecutionContext, NodeRegistry
        NodeRegistry.load_builtins()
        node_type = node.get("type") or node_data.get("node_type")
        registered = NodeRegistry.create(node_type) if node_type else None
        if registered is not None:
            work_dir = context.get("work_dir") or os.path.join(os.getcwd(), "data", "runs")
            os.makedirs(work_dir, exist_ok=True)
            from core.log_redaction import redact_log_message
            from core.secrets_vault import resolve_secrets
            ctx = ExecutionContext(
                job_id=context.get("job_id", "sync"),
                run_id=context["run_id"],
                node_id=node_id,
                work_dir=work_dir,
                cancel_check=context.get("cancel_check"),
                log_fn=lambda level, message: log_entry.setdefault("logs", []).append({"level": level, "message": redact_log_message(message)}),
                metadata=context,
            )
            merged_cfg = resolve_secrets({**node_data, **node_config})
            node_res = registered.run(input_data, merged_cfg, ctx)
            if node_res.status == "waiting":
                log_entry.update({"summary": node_res.summary, "metrics": node_res.metrics})
                return {"__caldrexa_waiting__": True, **node_res.outputs}
            if node_res.status == "skipped":
                log_entry.update({"summary": node_res.summary, "metrics": node_res.metrics})
                return {"__caldrexa_skipped__": True, **node_res.outputs}
            if node_res.status != "success":
                raise RuntimeError(node_res.error or f"Node '{node_title}' failed")
            log_entry.update({"summary": node_res.summary, "metrics": node_res.metrics})
            if context.get("include_previews"):
                log_entry["preview"] = node_res.preview
            return node_res.outputs
        gas_agent_id = node_data.get("gas_agent") or node.get("gas_agent")
        if gas_agent_id or node.get("type") == "gas_agent":
            from core.gas_bridge import CaldrexaGasBridge
            bridge = CaldrexaGasBridge()
            aid = gas_agent_id or node_data.get("agent_id")
            if not aid:
                raise RuntimeError("GAS agent node must specify a 'gas_agent' or 'agent_id'.")
            instructions = node_data.get("instructions") or node_title
            gas_res = bridge.execute_gas_task(aid, instructions, node_config)
            if gas_res.get("status") != "success":
                raise RuntimeError(gas_res.get("message") or gas_res.get("error") or "GAS execution failed")
            log_entry["summary"] = gas_res.get("summary", f"GAS Agent '{aid}' executed")
            log_entry["gas_details"] = gas_res
            return gas_res
        if not py_code:
            raise RuntimeError(
                f"Unregistered node type '{node_type}' cannot execute; "
                "select a catalog node or provide an explicit Python processing node."
            )
        exec_res = self.compiler.execute_custom_code(
            python_code=py_code,
            runtime_inputs=input_data,
            user_files=node_data.get("user_files", []),
            config=node_config,
        )
        if exec_res.get("status") != "success":
            raise RuntimeError(exec_res.get("error") or "Code execution failed")
        node_result = exec_res.get("result", {})
        log_entry["summary"] = node_result.get("summary", f"Node '{node_title}' completed successfully")
        log_entry["metrics"] = node_result.get("metrics", {})
        return node_result

    def _topological_waves(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> List[List[str]]:
        in_degree = {n["id"]: 0 for n in nodes}
        adj: Dict[str, List[str]] = {n["id"]: [] for n in nodes}
        for edge in edges:
            src = edge.get("source")
            tgt = edge.get("target")
            if src in adj and tgt in in_degree:
                adj[src].append(tgt)
                in_degree[tgt] += 1

        current_wave = [n_id for n_id, deg in in_degree.items() if deg == 0]
        waves: List[List[str]] = []
        visited = 0
        while current_wave:
            waves.append(current_wave)
            visited += len(current_wave)
            next_wave: List[str] = []
            for curr in current_wave:
                for neighbor in adj.get(curr, []):
                    in_degree[neighbor] -= 1
                    if in_degree[neighbor] == 0:
                        next_wave.append(neighbor)
            current_wave = next_wave

        if visited < len(nodes):
            raise ValueError("Pipeline contains a cycle; connect nodes as a directed acyclic graph")
        return waves

    def _topological_sort(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> List[str]:
        return [nid for wave in self._topological_waves(nodes, edges) for nid in wave]

    def _gather_inputs(
        self,
        node_id: str,
        incoming_edges: List[Dict[str, Any]],
        results: Dict[str, Any],
        skipped_nodes: Set[str],
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], bool]:
        from core.nodes.base import merge_input_values

        # A one-node Studio test can supply explicit input values without
        # inventing a synthetic upstream node. Seed values apply only to graph
        # roots; connected nodes continue to receive data from their edges.
        inputs: Dict[str, Any] = {}
        if not incoming_edges:
            seed_inputs = (context or {}).get("initial_inputs")
            if isinstance(seed_inputs, dict):
                inputs.update(seed_inputs)
        upstream: Dict[str, Any] = {}
        has_active_binding = bool(inputs)
        for edge in incoming_edges:
            src_id = edge.get("source")
            if src_id in skipped_nodes or src_id not in results:
                continue
            src_output = results[src_id]
            src_port = edge.get("sourceHandle") or edge.get("source_port") or "output"
            target_port = edge.get("targetHandle") or edge.get("target_port") or "input"
            if isinstance(src_output, dict) and src_port in _CONDITIONAL_PORTS:
                if src_port not in src_output:
                    continue
                value = src_output[src_port]
            elif isinstance(src_output, dict) and src_port in src_output:
                value = src_output[src_port]
            elif isinstance(src_output, dict) and src_output:
                value = next(iter(src_output.values()))
            else:
                value = src_output
            has_active_binding = True
            upstream[src_id] = src_output
            inputs[target_port] = merge_input_values(inputs.get(target_port), value)
            inputs[src_id] = src_output
        inputs["_upstream"] = upstream
        return inputs, has_active_binding
