# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
import sys
sys.path.insert(0, 'D:/Caldrexa')
from core.openrouter_client import OpenRouterClient

c = OpenRouterClient()
messages = [
    {
        "role": "system",
        "content": "You are Caldrexa OS, an autonomous geospatial AI operating system. Respond directly to the user in 2 concise sentences. Do not show reasoning or scratchpad."
    },
    {
        "role": "user",
        "content": "Stream real-time weather telemetry from https://api.open-meteo.com/v1/forecast?latitude=31.95&longitude=77.20&current=temperature_2m and alert if temperature exceeds 30C"
    }
]
res = c.chat_completion(messages, max_tokens=250)
print("RESULT:\n", res)
