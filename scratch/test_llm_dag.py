# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
import sys
import json
sys.path.insert(0, 'D:/Caldrexa')
from core.openrouter_client import OpenRouterClient

client = OpenRouterClient()
sys_prompt = """You are the Caldrexa Autonomous Geospatial & Workflow DAG Architect.
Break down user requests into a granular, multi-step pipeline DAG just like n8n or an enterprise spatial orchestrator.
Do NOT limit to 3 nodes. Use 4, 5, 6, 7 or more nodes as needed to faithfully represent real ingestion, cloud filtering, band math / index calculation, thresholding / classification, event triggering / webhook, and vector/raster export steps.

Output strictly valid JSON with no markdown formatting:
{
  "title": "Workflow Title",
  "nodes": [
    {
      "id": "node_1",
      "title": "Human-readable Title",
      "role": "Role / Category Name",
      "intent": "Detailed explanation of what this step executes",
      "studio_type": "analytics_studio",
      "icon": "satellite"
    }
  ],
  "edges": [
    {"source": "node_1", "target": "node_2"}
  ]
}"""

res = client.chat_completion([
    {"role": "system", "content": sys_prompt},
    {"role": "user", "content": "Ingest Sentinel-2 imagery, filter cloud cover under 10%, calculate NDVI vegetation index, threshold stressed vegetation zones, send webhook alert to slack, and export GeoJSON vector perimeter."}
])

cleaned = res.strip()
if cleaned.startswith("```json"):
    cleaned = cleaned[7:]
if cleaned.startswith("```"):
    cleaned = cleaned[3:]
if cleaned.endswith("```"):
    cleaned = cleaned[:-3]

parsed = json.loads(cleaned.strip())
print("SUCCESS! Nodes count:", len(parsed["nodes"]))
for n in parsed["nodes"]:
    print(" -", n["id"], ":", n["title"], "|", n.get("role"))
print("Edges count:", len(parsed["edges"]))
