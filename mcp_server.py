# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import json
from mcp.server.mcpserver import MCPServer

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from core.dynamic_compiler import DynamicCompilerEngine
from core.pipeline_engine import CaldrexaPipelineExecutor

compiler = DynamicCompilerEngine()
pipeline_executor = CaldrexaPipelineExecutor()

server = MCPServer(
    name="caldrexa",
    version="2.0.0",
    description="Caldrexa Autonomous Generative OS MCP Server"
)

@server.tool()
def caldrexa_synthesize_flow(prompt: str) -> str:
    flow = compiler.synthesize_flow(prompt)
    return json.dumps(flow, indent=2)

@server.tool()
def caldrexa_synthesize_node(prompt: str) -> str:
    node = compiler.synthesize_autonomous_node(prompt)
    return json.dumps(node, indent=2)

@server.tool()
def caldrexa_execute_code(code: str, config_json: str = "{}") -> str:
    try:
        config = json.loads(config_json)
    except Exception:
        config = {}
    result = compiler.execute_custom_code(python_code=code, config=config)
    if isinstance(result, dict):
        from core.verigeo.runtime import VeriGeoRuntimeMiddleware
        repaired_out, vr = VeriGeoRuntimeMiddleware(repair_policy="safe").verify_and_repair_node_output(
            "mcp_exec", result.get("result", result)
        )
        if "result" in result:
            result["result"] = repaired_out
        result["verigeo_verification"] = vr.to_dict()
        if not vr.ok and str((config or {}).get("strict_verigeo") or "").lower() in {"1", "true", "yes"}:
            result["status"] = "error"
            result["error"] = "; ".join(f.message for f in vr.errors) or "VeriGeo scientific verification failed."
    return json.dumps(result, indent=2)

@server.tool()
def caldrexa_execute_pipeline(nodes_json: str, edges_json: str) -> str:
    try:
        nodes = json.loads(nodes_json)
        edges = json.loads(edges_json)
    except Exception as e:
        return json.dumps({"status": "error", "message": f"Invalid JSON inputs: {str(e)}"})
    result = pipeline_executor.execute_graph(nodes=nodes, edges=edges, context={"verify_verigeo": True})
    return json.dumps(result, indent=2)

@server.tool()
def caldrexa_train_model(node_id: str, architecture: str = "RandomForest-Spectral", epochs: int = 25, learning_rate: float = 0.001) -> str:
    """Training requires a configured real ML/GPU worker; fabricated metrics are never returned."""
    result = {
        "status": "not_implemented",
        "node_id": node_id,
        "architecture": architecture,
        "error": (
            f"Real model training worker is not configured for architecture '{architecture}'. "
            "Use a Python processing node with real training data or connect a GPU training worker."
        ),
    }
    return json.dumps(result, indent=2)

@server.tool()
def caldrexa_list_workspace() -> str:
    base_dir = os.path.dirname(os.path.abspath(__file__))
    uploads_dir = os.path.join(base_dir, "data", "user_uploads")
    models_dir = os.path.join(base_dir, "data", "trained_models")
    annots_dir = os.path.join(base_dir, "data", "annotations")
    
    os.makedirs(uploads_dir, exist_ok=True)
    os.makedirs(models_dir, exist_ok=True)
    os.makedirs(annots_dir, exist_ok=True)
    
    workspace = {
        "user_uploads": os.listdir(uploads_dir),
        "trained_models": os.listdir(models_dir),
        "annotations": os.listdir(annots_dir)
    }
    return json.dumps(workspace, indent=2)

@server.tool()
def caldrexa_list_gas_agents() -> str:
    """Lists all available Geospatial Agentic Services (GAS) agents."""
    from core.gas_bridge import CaldrexaGasBridge
    bridge = CaldrexaGasBridge()
    agents = bridge.list_local_agents()
    return json.dumps({"status": "success", "total_agents": len(agents), "agents": agents}, indent=2)

@server.tool()
def caldrexa_invoke_gas_agent(agent_id: str, instructions: str, parameters_json: str = "{}") -> str:
    """Invokes a specific Geospatial Agentic Services (GAS) agent."""
    from core.gas_bridge import CaldrexaGasBridge
    try:
        params = json.loads(parameters_json)
    except Exception:
        params = {}
    bridge = CaldrexaGasBridge()
    result = bridge.execute_gas_task(agent_id, instructions, params)
    return json.dumps(result, indent=2)

if __name__ == "__main__":
    server.run(transport="stdio")
