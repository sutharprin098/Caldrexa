# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
import sys
sys.path.insert(0, 'D:/Caldrexa')
from core.openrouter_client import OpenRouterClient

client = OpenRouterClient()
print("Model:", client.model)
print("Configured:", client.is_configured())
try:
    reply = client.chat_completion([{"role": "user", "content": "Hello! Reply in 10 words."}])
    print("Reply:", reply)
except Exception as e:
    print("Error:", e)
