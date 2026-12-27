# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import json
import time
import urllib.request
import urllib.parse
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Any, Optional
from dataclasses import dataclass, asdict

base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if base_dir not in sys.path:
    sys.path.append(base_dir)

from core.dynamic_compiler import DynamicCompilerEngine
from core.api_registry import DynamicApiRegistry

@dataclass
class SwarmMessage:
    msg_id: str
    sender: str
    recipient: str
    role: str
    content: str
    timestamp: str
    payload: Optional[Dict[str, Any]] = None

class BaseSwarmAgent:
    def __init__(self, agent_id: str, name: str, role: str, expertise: str):
        self.agent_id = agent_id
        self.name = name
        self.role = role
        self.expertise = expertise
        self.inbox: List[SwarmMessage] = []
        self.status = "idle"

    def receive_message(self, msg: SwarmMessage):
        self.inbox.append(msg)

    def process_task(self, task_description: str, context: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

class WebScoutAgent(BaseSwarmAgent):
    def __init__(self):
        super().__init__(
            agent_id="agent_web_scout",
            name="Scout-1 (Global Web & Data Ingest)",
            role="Autonomous Web Researcher & Open Data Ingest",
            expertise="Dynamic web searching, custom API extraction, telemetry auto-negotiation, open data scraping"
        )
        self.registry = DynamicApiRegistry()

    def search_web_sources(self, query: str) -> List[Dict[str, Any]]:
        results = []

        # 1. Auto-extract any direct URLs and API keys from prompt and register dynamically
        prompt_apis = self.registry.extract_and_register_from_prompt(query)
        if prompt_apis:
            results.extend(prompt_apis)

        # 2. Match against user's dynamic custom API registry
        matched_apis = self.registry.find_matching_apis(query)
        for api in matched_apis:
            if not any(r.get("url") == api.get("url") for r in results):
                results.append(api)

        # Do not fill an unrelated request with seeded catalog entries. Every
        # returned endpoint is probed now so the swarm never reports a stale
        # seed status as a live source.
        verified = []
        for source in results:
            source = dict(source)
            try:
                secret = None
                if source.get("secret_name"):
                    from core.secrets_vault import get_secret
                    secret = get_secret(source["secret_name"])
                probe = self.registry.probe_endpoint(
                    source.get("url", ""),
                    source.get("auth_type", "none"),
                    secret,
                    source.get("header_name"),
                )
                source.update(probe)
                source["verified_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            except Exception as exc:
                source.update({"status": "unavailable", "error": str(exc)[:180]})
            verified.append(source)
        results = verified
        if not results:
            results.append({"status": "unavailable", "reason": "No registered or explicitly configured data source."})

        return results

    def process_task(self, task_description: str, context: Dict[str, Any]) -> Dict[str, Any]:
        self.status = "searching_web"
        found_sources = self.search_web_sources(task_description)
        self.status = "idle"
        return {
            "status": "success",
            "agent": self.name,
            "query": task_description,
            "sources_discovered": len(found_sources),
            "sources": found_sources,
            "summary": f"Scouted live web & discovered {len(found_sources)} open satellite / telemetry endpoints."
        }

class SpatialProtocolAgent(BaseSwarmAgent):
    def __init__(self):
        super().__init__(
            agent_id="agent_spatial_protocol",
            name="Protocol-2 (Spatial Parsing & Ingest)",
            role="CRS Projection & Raster Parser",
            expertise="Auto-detects GeoTIFF, NetCDF, GeoJSON, HDF5, reprojection to EPSG:4326/UTM"
        )

    def process_task(self, task_description: str, context: Dict[str, Any]) -> Dict[str, Any]:
        self.status = "parsing_spatial"
        sources = context.get("sources", [])
        resolved_layers = []
        for s in sources:
            active = str(s.get("status", "")).lower().startswith("http 2") or str(s.get("status", "")).lower().startswith("http 3")
            resolved_layers.append({
                "layer_name": s.get("title") or s.get("url") or "Unnamed source",
                "protocol": s.get("format") or "unknown",
                "crs": s.get("crs"),
                "bbox": s.get("bbox"),
                "bands": s.get("bands", []),
                "ready_for_pipeline": active,
                "verification_status": s.get("status", "unavailable"),
            })
        self.status = "idle"
        return {
            "status": "success",
            "agent": self.name,
            "layers_resolved": len(resolved_layers),
            "layers": resolved_layers,
            "summary": f"Inspected {len(resolved_layers)} discovered sources; only verified HTTP sources are marked ready for the pipeline."
        }

class AlgorithmArchitectAgent(BaseSwarmAgent):
    def __init__(self):
        super().__init__(
            agent_id="agent_algorithm_architect",
            name="Architect-3 (Dynamic Code & Model Synthesis)",
            role="Dynamic AI Code Generator",
            expertise="Writes isolated Python algorithms, neural network definitions, and zero-hardcoding math"
        )
        self.compiler = DynamicCompilerEngine()

    def process_task(self, task_description: str, context: Dict[str, Any]) -> Dict[str, Any]:
        self.status = "compiling_algorithms"
        sources = (context.get("scout") or {}).get("sources") or []
        enriched_task = task_description
        if sources:
            verified_urls = [s.get("url") for s in sources[:3] if s.get("url")]
            if verified_urls:
                enriched_task = f"{task_description}\nDiscovered verified endpoints: {', '.join(verified_urls)}"
        flow = self.compiler.synthesize_flow(enriched_task)
        self.status = "idle"
        return {
            "status": "success",
            "agent": self.name,
            "synthesized_nodes_count": len(flow.get("nodes", [])),
            "flow": flow,
            "summary": f"Synthesized {len(flow.get('nodes', []))} dynamic execution nodes from verified context."
        }

class DynamicAgentSpawner:
    """Tracks task-scoped capability roles without fabricating simulated outputs."""

    def __init__(self):
        self.custom_agent_counter = 0

    def spawn_specialized_agent(self, domain_need: str, task_context: str) -> BaseSwarmAgent:
        self.custom_agent_counter += 1
        agent_id = f"custom_agent_{self.custom_agent_counter}"
        name = f"Specialist-{self.custom_agent_counter} ({domain_need})"

        class DynamicallyCreatedAgent(BaseSwarmAgent):
            def __init__(self, aid, aname, dneed, tctx):
                super().__init__(
                    agent_id=aid,
                    name=aname,
                    role=f"Dedicated {dneed} Operator",
                    expertise=f"Task-scoped capability role for: {tctx}"
                )
                self.domain_need = dneed

            def process_task(self, task_description: str, context: Dict[str, Any]) -> Dict[str, Any]:
                self.status = "idle"
                return {
                    "status": "planned",
                    "agent": self.name,
                    "specialization": self.domain_need,
                    "sources_inspected": len(context.get("sources") or []),
                    "summary": f"Assigned capability role '{self.domain_need}' for autonomous planning."
                }

        return DynamicallyCreatedAgent(agent_id, name, domain_need, task_context)

class CaldrexaMultiAgentSwarmCoordinator:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(CaldrexaMultiAgentSwarmCoordinator, cls).__new__(cls)
            cls._instance.scout_agent = WebScoutAgent()
            cls._instance.spatial_agent = SpatialProtocolAgent()
            cls._instance.architect_agent = AlgorithmArchitectAgent()
            cls._instance.spawner = DynamicAgentSpawner()
            cls._instance.dynamic_agents: Dict[str, BaseSwarmAgent] = {}
            cls._instance.collaboration_log: List[SwarmMessage] = []
            cls._instance.is_coordinating = False
        return cls._instance

    def get_registered_agents(self) -> List[Dict[str, Any]]:
        agents = [
            {
                "id": self.scout_agent.agent_id,
                "name": self.scout_agent.name,
                "role": self.scout_agent.role,
                "expertise": self.scout_agent.expertise,
                "status": self.scout_agent.status,
                "type": "core_swarm_scout"
            },
            {
                "id": self.spatial_agent.agent_id,
                "name": self.spatial_agent.name,
                "role": self.spatial_agent.role,
                "expertise": self.spatial_agent.expertise,
                "status": self.spatial_agent.status,
                "type": "core_spatial_parser"
            },
            {
                "id": self.architect_agent.agent_id,
                "name": self.architect_agent.name,
                "role": self.architect_agent.role,
                "expertise": self.architect_agent.expertise,
                "status": self.architect_agent.status,
                "type": "core_algorithm_architect"
            }
        ]
        for aid, a in self.dynamic_agents.items():
            agents.append({
                "id": a.agent_id,
                "name": a.name,
                "role": a.role,
                "expertise": a.expertise,
                "status": a.status,
                "type": "dynamically_spawned_specialist"
            })
        return agents

    def log_collaboration(self, sender: str, recipient: str, role: str, content: str, payload: Optional[Dict[str, Any]] = None):
        msg = SwarmMessage(
            msg_id=f"msg_{len(self.collaboration_log) + 1:04d}",
            sender=sender,
            recipient=recipient,
            role=role,
            content=content,
            timestamp=time.strftime("%H:%M:%S"),
            payload=payload
        )
        self.collaboration_log.insert(0, msg)
        self.collaboration_log = self.collaboration_log[:50]

    def dispatch_swarm_mission(self, user_prompt: str) -> Dict[str, Any]:
        p_lower = user_prompt.lower()
        self.is_coordinating = True
        self.log_collaboration(
            sender="Swarm Coordinator",
            recipient="All Swarm Agents",
            role="Mission Dispatch",
            content=f"New autonomous objective received: '{user_prompt}'. Initiating multi-agent decomposition."
        )

        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="caldrexa-scout") as pool:
            scout_res = pool.submit(self.scout_agent.process_task, user_prompt, {}).result()
        self.log_collaboration(
            sender=self.scout_agent.name,
            recipient="Protocol-2",
            role="Data Delivery",
            content=f"Scouted {scout_res['sources_discovered']} live web/API data sources.",
            payload=scout_res
        )

        # Protocol inspection and specialist planning are independent once
        # source discovery is complete, so they run concurrently and both
        # deliver evidence to the final architect.
        specialist_role = None
        if scout_res.get("sources"):
            first_src = scout_res["sources"][0]
            src_domain = str(first_src.get("domain", "data")).capitalize()
            src_fmt = str(first_src.get("format", "stream"))
            specialist_role = f"{src_domain} ({src_fmt}) Integrator"
        else:
            specialist_role = "Autonomous Geospatial Planner"

        dyn_agent = self.spawner.spawn_specialized_agent(specialist_role, user_prompt)
        self.dynamic_agents[dyn_agent.agent_id] = dyn_agent
        # Keep dynamic_agents bounded.
        if len(self.dynamic_agents) > 50:
            oldest_key = next(iter(self.dynamic_agents))
            self.dynamic_agents.pop(oldest_key, None)
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="caldrexa-agents") as pool:
            spatial_future = pool.submit(self.spatial_agent.process_task, user_prompt, {"sources": scout_res.get("sources", [])})
            specialist_future = pool.submit(dyn_agent.process_task, user_prompt, {"sources": scout_res.get("sources", [])})
            spatial_res = spatial_future.result()
            spawned_agent_result = specialist_future.result()
        self.log_collaboration(
            sender=self.spatial_agent.name,
            recipient="Architect-3",
            role="Protocol Normalization",
            content=f"Inspected {spatial_res['layers_resolved']} discovered data layers and recorded verification status.",
            payload=spatial_res
        )

        self.log_collaboration(
            sender="Dynamic Agent Factory",
            recipient=dyn_agent.name,
            role="Agent Synthesis",
            content=f"Auto-spawned new specialist agent: {dyn_agent.name} for {specialist_role}.",
            payload=spawned_agent_result
        )

        architect_res = self.architect_agent.process_task(user_prompt, {
            "scout": scout_res,
            "spatial": spatial_res,
            "custom_specialist": spawned_agent_result
        })
        self.log_collaboration(
            sender=self.architect_agent.name,
            recipient="Swarm Coordinator",
            role="Flow Finalization",
            content=f"Synthesized full {architect_res['synthesized_nodes_count']}-node executable DAG with custom Python code.",
            payload=architect_res
        )

        self.is_coordinating = False

        return {
            "status": "success",
            "user_prompt": user_prompt,
            "agents_engaged": len(self.get_registered_agents()),
            "agents": self.get_registered_agents(),
            "scout_findings": scout_res,
            "spatial_layers": spatial_res,
            "flow": architect_res.get("flow"),
            "collaboration_history": [asdict(m) for m in self.collaboration_log[:15]]
        }
