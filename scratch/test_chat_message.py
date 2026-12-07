# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
import sys
sys.path.insert(0, 'D:/Caldrexa')
from backend.server import chat_message_handler, ChatMessageRequest

print("--- TEST 1: Synthesize Workflow with Weather API ---")
req1 = ChatMessageRequest(
    message="Stream real-time weather telemetry from https://api.open-meteo.com/v1/forecast?latitude=31.95&longitude=77.20&current=temperature_2m and alert if temperature exceeds 30C"
)
res1 = chat_message_handler(req1)
print("Status:", res1["status"])
print("Model:", res1["model"])
print("Action:", res1["action"])
print("Reply:", res1["reply"])
if "flow" in res1 and res1["flow"]:
    print("Nodes count:", len(res1["flow"]["nodes"]))
    for n in res1["flow"]["nodes"]:
        print("  - Node:", n["data"]["title"], "| Role:", n["data"]["role"])

print("\n--- TEST 2: General Chat / Question ---")
req2 = ChatMessageRequest(message="What is Caldrexa and how does it process geospatial data?")
res2 = chat_message_handler(req2)
print("Action:", res2["action"])
print("Reply:", res2["reply"])

print("\n--- TEST 3: Clear Command ---")
req3 = ChatMessageRequest(message="Hatao sab canvas se")
res3 = chat_message_handler(req3)
print("Action:", res3["action"])
print("Reply:", res3["reply"])
