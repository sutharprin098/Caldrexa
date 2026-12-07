# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import time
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
        node_map = {n['id']: n for n in nodes}
        results = {}
        execution_order = self._topological_sort(nodes, edges)
        
        execution_logs = []
        start_time = time.time()
        
        for node_id in execution_order:
            node = node_map.get(node_id)
            if not node:
                continue
                
            node_data = node.get('data', {})
            node_title = node_data.get('title') or node_data.get('label') or node.get('type', 'Custom Node')
            py_code = node_data.get('generated_code')
            node_config = node_data.get('config', {})
            user_files = node_data.get('user_files', [])
            
            input_data = self._gather_inputs(node_id, edges, results)
            
            log_entry = {
                "node_id": node_id,
                "node_title": node_title,
                "status": "running",
                "timestamp": time.strftime("%H:%M:%S")
            }
            execution_logs.append(log_entry)
            
            try:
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
                    synth = self.compiler.synthesize_autonomous_node(node_title)
                    exec_res = self.compiler.execute_custom_code(synth["generated_code"], runtime_inputs=input_data)
                    node_result = exec_res.get("result", {})
                    results[node_id] = node_result
                    log_entry["status"] = "completed"
                    log_entry["summary"] = node_result.get("summary", "OK")

            except Exception as e:
                logger.error(f"Error executing dynamic node {node_id} ({node_title}): {str(e)}")
                log_entry["status"] = "failed"
                log_entry["error"] = str(e)
                results[node_id] = {"error": str(e)}

        total_time = round(time.time() - start_time, 2)
        return {
            "status": "success",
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
            for n in nodes:
                if n['id'] not in sorted_order:
                    sorted_order.append(n['id'])
                    
        return sorted_order

    def _gather_inputs(self, node_id: str, edges: List[Dict[str, Any]], results: Dict[str, Any]) -> Dict[str, Any]:
        inputs = {}
        for edge in edges:
            if edge.get('target') == node_id:
                src_id = edge.get('source')
                if src_id in results:
                    inputs[src_id] = results[src_id]
        return inputs
