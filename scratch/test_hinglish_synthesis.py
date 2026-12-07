# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import sys
sys.path.insert(0, 'D:/Caldrexa')
from core.dynamic_compiler import DynamicCompilerEngine

compiler = DynamicCompilerEngine()
prompt = "connect kar ke ek real time alert dashboard banao jisme sentinel ingest ho, cloud filter ho, ndvi calculate ho, email alert jaye agar stress ho aur dashboard me real time metrics dikhe"
flow = compiler.synthesize_flow(prompt)
print("Synthesized flow title:", flow.get("flow_title"))
print("Total nodes:", len(flow.get("nodes", [])))
for n in flow.get("nodes", []):
    d = n["data"]
    print(f"  [{n['id']}] {d['title']} | Category: {d['category']} | Icon: {d.get('icon')}")
print("Total edges:", len(flow.get("edges", [])))
for e in flow.get("edges", []):
    print(f"  {e['source']} -> {e['target']}")
