# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
import sys
import json
import re
sys.path.insert(0, 'D:/Caldrexa')
from core.openrouter_client import OpenRouterClient

client = OpenRouterClient()
sys_prompt = """You are the Caldrexa Autonomous Geospatial & Workflow DAG Architect.
Your job is to decompose any user request into a granular, multi-step pipeline DAG with whatever number of nodes is appropriate (e.g. 2, 4, 5, 6, 7 nodes - NEVER artificially restricted to 3).
Each node must represent an individual stage like in n8n (e.g. Ingestion, Filtering, Transformation/Band Math, Analytics/Index Calculation, AI Detection/Classification, Notification/Webhook, Vector/Raster Export).

Return ONLY valid JSON matching this schema:
{
  "title": "Workflow Title",
  "nodes": [
    {
      "id": "node_1",
      "title": "Node Title",
      "role": "Role Title",
      "intent": "Specific technical instructions for this step",
      "category": "Category name",
      "category_color": "#0284C7",
      "studio_type": "analytics_studio"
    }
  ],
  "edges": [
    {"source": "node_1", "target": "node_2"}
  ]
}"""

prompt = "Ingest Sentinel-2 imagery, filter cloud cover under 10%, calculate NDVI vegetation index, threshold stressed vegetation zones, send webhook alert to slack, and export GeoJSON vector perimeter."

raw = client.chat_completion([
    {"role": "system", "content": sys_prompt},
    {"role": "user", "content": prompt}
])

json_match = re.search(r'\{.*\}', raw, re.DOTALL)
if json_match:
    parsed = json.loads(json_match.group(0))
    print("Decomposition succeeded!")
    print("Flow Title:", parsed.get("title"))
    print("Total Nodes:", len(parsed.get("nodes", [])))
    for n in parsed.get("nodes", []):
        print(f"  [{n.get('id')}] {n.get('title')} ({n.get('role')})")
    print("Total Edges:", len(parsed.get("edges", [])))
    for e in parsed.get("edges", []):
        print(f"  {e.get('source')} -> {e.get('target')}")
else:
    print("Failed to find JSON block in output:", raw)
