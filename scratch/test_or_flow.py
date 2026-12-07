# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
from core.openrouter_client import OpenRouterClient
import json

c = OpenRouterClient()
sys_prompt = """You are Caldrexa, an expert autonomous geospatial AI operating system.
Always return your response as a valid JSON object with the following schema:
{
  "reply": "Brief explanation of the solution or answer.",
  "is_workflow": true or false,
  "flow_title": "Optional workflow title",
  "nodes": [
    {
      "title": "Node title",
      "role": "Role description",
      "category": "Sensor | AI Model | Analytics | Trigger",
      "color": "#0284C7 or #8B5CF6 or #10B981 or #FF6D5A",
      "endpoint_url": "URL if any",
      "python_code": "Python executable code with def execute_node(input_data=None, user_files=None, config=None):"
    }
  ]
}
Do not include markdown code block backticks around the json, return ONLY the raw JSON object."""

messages = [
    {"role": "system", "content": sys_prompt},
    {"role": "user", "content": "Fetch drone orthomosaic imagery and detect damaged buildings with YOLO"}
]

try:
    res = c.chat_completion(messages, max_tokens=1500)
    print("RAW RESPONSE LENGTH:", len(res))
    print("PREVIEW:", res[:300])
    # Extract JSON robustly using regex
    import re
    json_match = re.search(r"\{[\s\S]*\}", res)
    if json_match:
        data = json.loads(json_match.group(0))
        print("PARSED JSON SUCCESSFULLY!")
        print("Reply:", data.get("reply"))
        print("Is workflow:", data.get("is_workflow"))
        print("Nodes count:", len(data.get("nodes", [])))
        for n in data.get("nodes", []):
            print(" - Node:", n.get("title"), "(", n.get("role"), ")")
    else:
        print("No JSON found in response.")
except Exception as e:
    print("ERROR:", e)
