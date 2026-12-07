# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import urllib.request
import json

# 1. Test Connections Save
req_data = json.dumps({
    'openrouter_model': 'nvidia/nemotron-3.5-lightning:free',
    'supabase_url': 'https://my-own-project.supabase.co',
    'supabase_key': 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.dummy',
    'supabase_table_prefix': 'caldrexa_executions'
}).encode()

req = urllib.request.Request('http://127.0.0.1:8765/api/connections/save', data=req_data, headers={'Content-Type': 'application/json'})
res = urllib.request.urlopen(req)
print('Save connections result:', res.read().decode())

# 2. Test Connections Load
res_load = urllib.request.urlopen('http://127.0.0.1:8765/api/connections/load')
print('Load connections result:', res_load.read().decode())

# 3. Test Dynamic Node Execution
node_data = {
    'node': {
        'id': 'test_node_1',
        'data': {
            'title': 'Dynamic NDVI Processor',
            'role': 'Raster Calculation',
            'generated_code': """def execute_node(input_data=None, config=None):
    return {
        'status': 'success',
        'metrics': {'ndvi_mean': 0.642, 'vegetation_area_ha': 12450.8},
        'summary': 'Processed 512x512 raster pixels'
    }
"""
        }
    }
}
req2 = urllib.request.Request('http://127.0.0.1:8765/api/execute/test-step', data=json.dumps(node_data).encode(), headers={'Content-Type': 'application/json'})
res2 = urllib.request.urlopen(req2)
print('Test step execution result:', res2.read().decode())
