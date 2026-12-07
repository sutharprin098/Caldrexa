# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
import sys
sys.path.insert(0, 'D:/Caldrexa')
from backend.server import chat_message_handler, ChatMessageRequest, pipeline_executor

print("--- TEST 1: Greeting 'hi' ---")
req_hi = ChatMessageRequest(message="hi")
res_hi = chat_message_handler(req_hi)
print("Action:", res_hi["action"])
print("Reply:", res_hi["reply"])
assert res_hi["action"] == "chat", "Greeting should not synthesize flow!"

print("\n--- TEST 2: GEE Sentinel-2 dNBR Burn Severity Workflow ---")
prompt = "Ingest pre-fire and post-fire Sentinel-2 imagery, compute Normalized Burn Ratio NBR, calculate dNBR difference raster, classify burn severity into USGS levels, and export GeoJSON disaster polygon"
req_gee = ChatMessageRequest(message=prompt)
res_gee = chat_message_handler(req_gee)
print("Status:", res_gee["status"])
print("Action:", res_gee["action"])
print("Nodes Synthesized:")
flow = res_gee["flow"]
for n in flow["nodes"]:
    print(f"  - [{n['id']}] {n['data']['title']} (Role: {n['data']['role']})")

print("\n--- TEST 3: Executing GEE Pipeline Nodes ---")
exec_res = pipeline_executor.execute_graph(flow["nodes"], flow["edges"])
print("Execution Status:", exec_res.get("status"))
print("Execution Time:", exec_res.get("execution_time_seconds"), "seconds")
for log_item in exec_res.get("logs", []):
    print(f"Node [{log_item['node_id']}] '{log_item['node_title']}': {log_item['status']} - {log_item.get('summary', log_item.get('error'))}")
for nid, res_val in exec_res.get("results", {}).items():
    print(f"\nResult data for {nid}:")
    for k, v in res_val.items():
        if k != "full_geojson":
            print(f"  {k}: {v}")
