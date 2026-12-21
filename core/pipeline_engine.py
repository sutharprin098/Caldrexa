# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import time
import os
import tempfile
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
        JobStore.validate_pipeline(nodes, edges)
        cancel_check = context.get("cancel_check")
        max_retries = max(0, int(context.get("max_retries", 0) or 0))
        node_map = {n['id']: n for n in nodes}
        results = {}
        execution_order = self._topological_sort(nodes, edges)
        
        execution_logs = []
        start_time = time.time()
        
        failed = False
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
            py_code = node_data.get('generated_code')
            node_config = node_data.get('config', {})
            from core.secrets_vault import resolve_secrets
            node_config = resolve_secrets(node_config)
            user_files = node_data.get('user_files', [])
            
            input_data = self._gather_inputs(node_id, edges, results)
            
            log_entry = {
                "node_id": node_id,
                "node_title": node_title,
                "status": "running",
                "timestamp": time.strftime("%H:%M:%S")
            }
            execution_logs.append(log_entry)
            
            registered = None
            ctx = None
            try:
                from core.nodes.base import ExecutionContext, NodeRegistry
                import core.nodes.pipeline_nodes  # register built-ins
                node_type = node.get("type") or node_data.get("node_type")
                registered = NodeRegistry.create(node_type) if node_type else None
                if registered is not None and not py_code:
                    work_dir = context.get("work_dir") or os.path.join(os.getcwd(), "data", "runs")
                    os.makedirs(work_dir, exist_ok=True)
                    ctx = ExecutionContext(
                        job_id=context.get("job_id", "sync"), run_id=context.get("run_id", uuid.uuid4().hex),
                        node_id=node_id, work_dir=work_dir, cancel_check=cancel_check,
                        log_fn=lambda level, message: log_entry.setdefault("logs", []).append({"level": level, "message": message}),
                        metadata=context,
                    )
                    node_res = registered.run(input_data, node_config, ctx)
                    if node_res.status != "success":
                        raise RuntimeError(node_res.error or f"Node '{node_title}' failed")
                    results[node_id] = node_res.outputs
                    log_entry.update({"status": "completed", "summary": node_res.summary, "metrics": node_res.metrics})
                    continue
                gas_agent_id = node_data.get('gas_agent') or node.get('gas_agent')
                if gas_agent_id or node.get('type') == 'gas_agent':
                    from core.gas_bridge import CaldrexaGasBridge
                    bridge = CaldrexaGasBridge()
                    aid = gas_agent_id or node_data.get('agent_id') or "spatial_analysis_agent"
                    instructions = node_data.get('instructions') or node_title
                    gas_res = bridge.execute_gas_task(aid, instructions, node_config)
                    results[node_id] = gas_res
                    log_entry["status"] = "completed"
                    log_entry["summary"] = gas_res.get("summary", f"GAS Agent '{aid}' executed")
                    log_entry["gas_details"] = gas_res
                elif py_code:
                    exec_res = self.compiler.execute_custom_code(
                        python_code=py_code,
                        runtime_inputs=input_data,
                        user_files=user_files,
                        config=node_config
                    )
                    
                    if exec_res.get("status") == "success":
                        node_result = exec_res.get("result", {})
                        results[node_id] = node_result
                        log_entry["status"] = "completed"
                        log_entry["summary"] = node_result.get("summary", f"Node '{node_title}' completed successfully")
                        log_entry["metrics"] = node_result.get("metrics", {})
                    else:
                        raise RuntimeError(exec_res.get("error", "Code execution failed"))
                else:
                    # Agent-generated production graphs must never silently turn
                    # an unknown node into an invented implementation.  Manual
                    # legacy graphs retain the old fallback for compatibility,
                    # while AI/agent runs fail loudly and can be repaired from
                    # the real worker result.
                    if str(context.get("mode", "manual")).lower() in {"ai", "agent", "autonomous"}:
                        raise RuntimeError(
                            f"Unregistered node type '{node.get('type')}' cannot execute in agent mode; "
                            "select a catalog node or provide an explicit Python processing node."
                        )
                    synth = self.compiler.synthesize_autonomous_node(node_title)
                    exec_res = self.compiler.execute_custom_code(synth["generated_code"], runtime_inputs=input_data)
                    node_result = exec_res.get("result", {})
                    results[node_id] = node_result
                    log_entry["status"] = "completed"
                    log_entry["summary"] = node_result.get("summary", "OK")

            except Exception as e:
                if max_retries > 0:
                    for attempt in range(1, max_retries + 1):
                        if callable(cancel_check) and cancel_check():
                            break
                        log_entry.setdefault("retries", []).append(attempt)
                        try:
                            if registered is not None and not py_code:
                                node_res = registered.run(input_data, node_config, ctx)
                                if node_res.status == "success":
                                    results[node_id] = node_res.outputs
                                    log_entry.update({"status": "completed", "summary": node_res.summary, "metrics": node_res.metrics})
                                    break
                        except Exception as retry_error:
                            e = retry_error
                    if log_entry.get("status") == "completed":
                        continue
                logger.error(f"Error executing dynamic node {node_id} ({node_title}): {str(e)}")
                log_entry["status"] = "failed"
                log_entry["error"] = str(e)
                results[node_id] = {"error": str(e)}
                failed = True

        total_time = round(time.time() - start_time, 2)
        return {
            "status": "failed" if failed else "success",
            "execution_time_seconds": total_time,
            "logs": execution_logs,
            "results": results
        }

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
