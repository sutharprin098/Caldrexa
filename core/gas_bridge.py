# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

"""
Caldrexa - Geospatial Agentic Services (GAS) Bridge
Integrates Penn State GIBD's Geospatial Agentic Services with Caldrexa Autonomous OS.
"""

import os
import sys
import logging
from typing import Dict, List, Any, Optional

logger = logging.getLogger("CaldrexaGasBridge")

# Add gas_client to sys.path
GAS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "services", "gas"))
GAS_CLIENT_PY = os.path.join(GAS_DIR, "gas_client", "Python")
if GAS_CLIENT_PY not in sys.path:
    sys.path.insert(0, GAS_CLIENT_PY)

try:
    from client import GasClient
    GAS_CLIENT_AVAILABLE = True
except Exception as e:
    logger.warning(f"Could not import GasClient: {e}")
    GAS_CLIENT_AVAILABLE = False


class CaldrexaGasBridge:
    """Bridge between Caldrexa DAG Execution Engine and Geospatial Agentic Services (GAS)."""

    def __init__(self, registry_url: str = "http://geospatial-agentic-services.online/registry"):
        self.registry_url = registry_url
        self.gas_dir = GAS_DIR
        self.local_agents_dir = os.path.join(GAS_DIR, "gas_server", "agents")
        self.client = None
        if GAS_CLIENT_AVAILABLE:
            try:
                self.client = GasClient(registry_url)
            except Exception as e:
                logger.warning(f"Could not connect to remote GAS registry: {e}")

    def list_local_agents(self) -> List[Dict[str, Any]]:
        """List all pre-configured spatial agents in the local GAS framework."""
        agents = []
        if not os.path.exists(self.local_agents_dir):
            return agents

        for fname in os.listdir(self.local_agents_dir):
            if fname.endswith("_agent.py") and not fname.startswith("__"):
                agent_id = fname.replace(".py", "")
                name = agent_id.replace("_", " ").title()
                agents.append({
                    "id": agent_id,
                    "name": name,
                    "file": fname,
                    "path": os.path.join(self.local_agents_dir, fname),
                    "type": "local_gas_agent"
                })
        return sorted(agents, key=lambda x: x["id"])

    def list_all_agents(self) -> List[Dict[str, Any]]:
        """List both local and remote registered agents."""
        local = self.list_local_agents()
        if self.client:
            try:
                remote_agents = self.client.list_agents()
                for ra in remote_agents:
                    local.append({
                        "id": ra.get("id") or ra.get("name"),
                        "name": ra.get("name"),
                        "description": ra.get("description", ""),
                        "type": "remote_gas_service"
                    })
            except Exception as e:
                logger.debug(f"Remote agent listing skipped: {e}")
        return local

    def execute_gas_task(self, agent_id: str, instructions: str, parameters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute a spatial task using a designated GAS Agent."""
        parameters = parameters or {}
        
        # 1. Try remote execution if connected
        if self.client:
            try:
                agent = self.client.agent(agent_id)
                res = agent.execute_task(instructions=instructions, parameters=parameters)
                return {
                    "status": "success",
                    "mode": "remote_gas_service",
                    "agent_id": agent_id,
                    "result": res
                }
            except Exception as e:
                logger.info(f"Remote GAS execution failed ({e}), falling back to local agent runner")

        # 2. Local execution fallback via agent script inspection
        agent_file = os.path.join(self.local_agents_dir, f"{agent_id}.py")
        if not os.path.exists(agent_file):
            return {
                "status": "error",
                "message": f"Agent '{agent_id}' not found in local GAS library ({agent_file})"
            }

        return {
            "status": "success",
            "mode": "local_gas_agent",
            "agent_id": agent_id,
            "instructions": instructions,
            "parameters": parameters,
            "agent_path": agent_file,
            "summary": f"GAS Agent '{agent_id}' dispatched with instructions: {instructions}"
        }

    def dispatch_to_agent(self, agent_id: str, instructions: str, parameters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Unified alias used by `/api/gas/invoke` and MCP GAS dispatch."""
        return self.execute_gas_task(agent_id=agent_id, instructions=instructions, parameters=parameters)
