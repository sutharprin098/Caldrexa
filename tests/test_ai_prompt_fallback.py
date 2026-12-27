# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import unittest
from unittest.mock import patch

from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import AiPromptNode


class TestAiPromptFallback(unittest.TestCase):
    def test_provider_outage_preserves_verified_data_for_text_summary(self):
        ctx = ExecutionContext(run_id="r", job_id="j", node_id="ai", work_dir=".")
        upstream = {"source": "usgs_feeds", "metrics": {"feature_count": 4, "max_magnitude": 5.2}}
        with patch("core.ai_router.AIRouterClient.chat_completion", side_effect=RuntimeError("provider unavailable")):
            result = AiPromptNode().run({"data": upstream}, {"output_mode": "text"}, ctx)
        self.assertEqual(result.status, "success")
        self.assertTrue(result.metrics["ai_fallback"])
        self.assertIn("feature_count=4", result.outputs["result"]["ai_text"])
        self.assertEqual(result.outputs["result"]["upstream"], upstream)


if __name__ == "__main__":
    unittest.main()
