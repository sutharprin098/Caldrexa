# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import time
import os
import uuid
import logging
from typing import Dict, List, Any, Optional

from core.dynamic_compiler import DynamicCompilerEngine

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("CaldrexaEngine")

class CaldrexaPipelineExecutor:
    def __init__(self):
        self.compiler = DynamicCompilerEngine()
        self.execution_cache = {}

    def execute_graph(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        context = dict(context or {})
        from core.queue.job_store import JobStore
        from core.workflow_model import normalize_node, normalize_edges
        nodes = [normalize_node(node) for node in nodes]
        JobStore.validate_pipeline(nodes, edges)
        edges = normalize_edges(edges)
        context.setdefault("run_id", uuid.uuid4().hex)
        cancel_check = context.get("cancel_check")
        max_retries = max(0, int(context.get("max_retries", 0) or 0))
        node_map = {n['id']: n for n in nodes}
        results = {}
        execution_order = self._topological_sort(nodes, edges)
        
        execution_logs = []
        start_time = time.time()
        
        failed = False
        waiting = False
        for node_id in execution_order:
            if callable(cancel_check) and cancel_check():
                execution_logs.append({"node_id": node_id, "status": "cancelled", "timestamp": time.strftime("%H:%M:%S")})
                failed = True
                break
            node = node_map.get(node_id)
            if not node:
                continue
                
            node_data = node.get('data', {})
            node_title = node_data.get('title') or node_data.get('label') or node.get('type', 'Custom Node')
            node_config = node_data['config']
            from core.secrets_vault import resolve_secrets
            node_config = resolve_secrets(node_config)
            
            input_data = self._gather_inputs(node_id, edges, results)
            
            log_entry = {
                "node_id": node_id,
                "node_title": node_title,
                "status": "running",
                "timestamp": time.strftime("%H:%M:%S")
            }
            execution_logs.append(log_entry)
            
            default_tries = context.get("max_tries", max_retries + 1)
            max_tries = max(1, int(node_config.get("maxTries", node_config.get("max_tries", default_tries)) or 1))
            if not node_config.get("retryOnFail", node_config.get("retry_on_fail", True)):
                max_tries = 1
            for attempt in range(max_tries):
                if attempt:
                    if callable(cancel_check) and cancel_check():
                        log_entry["status"] = "cancelled"
                        failed = True
                        break
                    log_entry.setdefault("retries", []).append(attempt)
                try:
                    results[node_id] = self._run_node_once(node, input_data, node_config, context, log_entry)
                    if isinstance(results[node_id], dict) and results[node_id].pop("__caldrexa_waiting__", False):
                        log_entry['status'] = 'waiting'
                        waiting = True
                    else:
                        log_entry['status'] = 'completed'
                    break
                except Exception as exc:
                    if attempt + 1 == max_tries:
                        logger.error("Error executing node %s (%s): %s", node_id, node_title, exc)
                        log_entry.update(status="failed", error=str(exc))
                        results[node_id] = {"error": str(exc)}
                        failed = True
            if log_entry["status"] == "cancelled" or waiting:
                break

        total_time = round(time.time() - start_time, 2)
        execution_result = {
            "status": "failed" if failed else ("waiting" if waiting else "success"),
            "execution_time_seconds": total_time,
            "logs": execution_logs,
            "results": results
        }
        # Autonomous runs can opt into the same bounded repair loop exposed by
        # the agent API. Manual runs never make a hidden model call.
        if failed and context.get("auto_repair") and str(context.get("mode", "")).lower() in {"ai", "agent", "autonomous"}:
            attempts = max(0, min(int(context.get("repair_attempts", 1) or 0), 3))
            if attempts:
                try:
                    from core.autonomous_agent import AutonomousWorkflowAgent
                    error = " | ".join(str(log.get("error")) for log in execution_logs if log.get("status") == "failed") or "workflow execution failed"
                    edited = AutonomousWorkflowAgent(executor=self).modify(
                        nodes, edges,
                        f"Repair this workflow using the actual execution error. Preserve successful work. Error: {error}",
                        {"execution_result": execution_result, "repair_attempt": 1},
                    )
                    repaired_context = dict(context)
                    repaired_context.update({"auto_repair": False, "repair_attempts": attempts - 1})
                    repaired = self.execute_graph(edited["nodes"], edited["edges"], repaired_context)
                    return {
                        **repaired,
                        "repair": {
                            "attempted": True,
                            "initial": execution_result,
                            "error": error,
                            "validation": edited.get("validation"),
                        },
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
        import core.nodes.pipeline_nodes  # register built-ins
        node_type = node.get("type") or node_data.get("node_type")
        registered = NodeRegistry.create(node_type) if node_type else None
        # The planner mirrors editable Python node code into generated_code.
        # Keep the catalog node's input, analysis, and output contracts.
        catalog_python = node_type == "python_process" and py_code == node_data.get("config", {}).get("code")
        if registered is not None and (not py_code or catalog_python):
            work_dir = context.get("work_dir") or os.path.join(os.getcwd(), "data", "runs")
            os.makedirs(work_dir, exist_ok=True)
            ctx = ExecutionContext(
                job_id=context.get("job_id", "sync"), run_id=context["run_id"],
                node_id=node_id, work_dir=work_dir, cancel_check=context.get("cancel_check"),
                log_fn=lambda level, message: log_entry.setdefault("logs", []).append({"level": level, "message": message}),
                metadata=context,
            )
            node_res = registered.run(input_data, node_config, ctx)
            if node_res.status == "waiting":
                log_entry.update({"summary": node_res.summary, "metrics": node_res.metrics})
                return {"__caldrexa_waiting__": True, **node_res.outputs}
            if node_res.status != "success":
                raise RuntimeError(node_res.error or f"Node '{node_title}' failed")
            log_entry.update({"summary": node_res.summary, "metrics": node_res.metrics})
            return node_res.outputs
        gas_agent_id = node_data.get('gas_agent') or node.get('gas_agent')
        if gas_agent_id or node.get('type') == 'gas_agent':
            from core.gas_bridge import CaldrexaGasBridge
            bridge = CaldrexaGasBridge()
            aid = gas_agent_id or node_data.get('agent_id') or "spatial_analysis_agent"
            instructions = node_data.get('instructions') or node_title
            gas_res = bridge.execute_gas_task(aid, instructions, node_config)
            if gas_res.get("status") != "success":
                raise RuntimeError(gas_res.get("message") or gas_res.get("error") or "GAS execution failed")
            log_entry["summary"] = gas_res.get("summary", f"GAS Agent '{aid}' executed")
            log_entry["gas_details"] = gas_res
            return gas_res
        if not py_code:
            if str(context.get("mode", "manual")).lower() in {"ai", "agent", "autonomous"}:
                raise RuntimeError(
                    f"Unregistered node type '{node_type}' cannot execute in agent mode; "
                    "select a catalog node or provide an explicit Python processing node."
                )
            py_code = self.compiler.synthesize_autonomous_node(node_title)["generated_code"]
        exec_res = self.compiler.execute_custom_code(
            python_code=py_code, runtime_inputs=input_data,
            user_files=node_data.get("user_files", []), config=node_config,
        )
        if exec_res.get("status") != "success":
            raise RuntimeError(exec_res.get("error") or "Code execution failed")
        node_result = exec_res.get("result", {})
        log_entry["summary"] = node_result.get("summary", f"Node '{node_title}' completed successfully")
        log_entry["metrics"] = node_result.get("metrics", {})
        return node_result

    def _topological_sort(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]]) -> List[str]:
        in_degree = {n['id']: 0 for n in nodes}
        adj = {n['id']: [] for n in nodes}
        
        for edge in edges:
            src = edge.get('source')
            tgt = edge.get('target')
            if src in adj and tgt in in_degree:
                adj[src].append(tgt)
                in_degree[tgt] += 1
                
        queue = [n_id for n_id, deg in in_degree.items() if deg == 0]
        sorted_order = []
        
        while queue:
            curr = queue.pop(0)
            sorted_order.append(curr)
            for neighbor in adj.get(curr, []):
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    queue.append(neighbor)
                    
        if len(sorted_order) < len(nodes):
            raise ValueError("Pipeline contains a cycle; connect nodes as a directed acyclic graph")
                    
        return sorted_order

    def _gather_inputs(self, node_id: str, edges: List[Dict[str, Any]], results: Dict[str, Any]) -> Dict[str, Any]:
        from core.nodes.base import merge_input_values
        inputs = {}
        upstream = {}
        for edge in edges:
            if edge.get('target') == node_id:
                src_id = edge.get('source')
                if src_id in results:
                    src_output = results[src_id]
                    upstream[src_id] = src_output
                    src_port = edge.get('sourceHandle') or edge.get('source_port') or 'output'
                    target_port = edge.get('targetHandle') or edge.get('target_port') or 'input'
                    value = src_output.get(src_port) if isinstance(src_output, dict) and src_port in src_output else (next(iter(src_output.values())) if isinstance(src_output, dict) and src_output else src_output)
                    inputs[target_port] = merge_input_values(inputs.get(target_port), value)
                    # Preserve the legacy source-keyed view for custom code.
                    inputs[src_id] = src_output
        inputs['_upstream'] = upstream
        return inputs
