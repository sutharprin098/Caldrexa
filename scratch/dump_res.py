# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import sys
sys.path.insert(0, 'D:/Caldrexa')
from core.openrouter_client import OpenRouterClient

client = OpenRouterClient()
sys_prompt = "You are a workflow synthesizer. Return valid JSON only with keys: title, nodes, edges."

res = client.chat_completion([
    {"role": "system", "content": sys_prompt},
    {"role": "user", "content": "Ingest Sentinel-2 imagery, filter cloud cover under 10%, calculate NDVI vegetation index, threshold stressed vegetation zones, send webhook alert to slack, and export GeoJSON vector perimeter."}
])

with open("D:/Caldrexa/scratch/raw_res.txt", "w", encoding="utf-8") as f:
    f.write(res)
print("Saved raw output, length:", len(res))
