# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import sys
sys.path.insert(0, 'D:/Caldrexa')
from core.openrouter_client import OpenRouterClient
client = OpenRouterClient()
client.model = 'nvidia/nemotron-3.5-lightning:free'
prompt = 'connect kar ke ek real time alert dashboard banao jisme sentinel ingest ho, cloud filter ho, ndvi calculate ho, email alert jaye agar stress ho aur dashboard me real time metrics dikhe'
res = client.chat_completion([
    {'role': 'system', 'content': 'You are an autonomous workflow architect. Translate user requirements (even in Hindi/Hinglish) into English and list the workflow steps. Output only 5 to 7 numbered lines in English. Example: 1. Ingest Sentinel-2 Satellite Data\\n2. Cloud QA Filter\\n3. NDVI Calculation\\n4. Stress Anomaly Detector\\n5. Email Alert Dispatcher\\n6. Real-Time Metrics Dashboard'},
    {'role': 'user', 'content': prompt}
])
with open('D:/Caldrexa/scratch/hinglish_out.txt', 'w', encoding='utf-8') as out:
    out.write(res)
print('Done!')
