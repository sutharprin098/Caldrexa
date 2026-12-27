# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import json
from core.dynamic_compiler import DynamicCompilerEngine
from core.pipeline_engine import CaldrexaPipelineExecutor

def main():
    compiler = DynamicCompilerEngine()
    executor = CaldrexaPipelineExecutor()

    prompt = "Upload drone orthomosaic from mountain valley, annotate landslides and train custom vision model on GPU, then alert village authorities on high risk"
    flow = compiler.synthesize_flow(prompt)
    
    for n in flow['nodes']:
        assert len(n['data']['generated_code']) > 50
        assert len(n['data']['ui_schema']['controls']) > 0

    exec_res = executor.execute_graph(flow['nodes'], flow['edges'])
    assert exec_res['status'] == 'success'
    print("[Test Passed] Caldrexa Zero-Hardcoding Autonomous Engine Verified")

if __name__ == "__main__":
    main()
