# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

from typing import Dict, Any, Optional
from core.dynamic_compiler import DynamicCompilerEngine

class PromptToFlowSynthesizer:
    def __init__(self, api_key: Optional[str] = None):
        self.compiler = DynamicCompilerEngine(gemini_api_key=api_key)
        
    def synthesize_flow_from_prompt(self, user_prompt: str) -> Dict[str, Any]:
        return self.compiler.synthesize_flow(user_prompt)
