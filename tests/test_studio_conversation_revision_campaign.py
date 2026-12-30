# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from scripts.validate_studio_conversation_revisions import _decode_sse, _revision_prompts


def test_revision_campaign_contains_one_initial_prompt_and_requested_edits():
    prompts = _revision_prompts(20)

    assert len(prompts) == 21
    assert prompts[0].startswith("Create a workflow")
    assert "Revision 01" in prompts[1]
    assert "revision_20" in prompts[-1]


def test_revision_campaign_decodes_result_and_error_sse_frames():
    events = _decode_sse(
        'event: step\ndata: {"id":"plan","status":"done"}\n\n'
        'event: result\ndata: {"action":"agent_run","status":"success"}\n\n'
        'event: error\ndata: {"detail":"failed"}\n\n'
    )

    assert [event["event"] for event in events] == ["step", "result", "error"]
    assert events[1]["data"]["status"] == "success"
    assert events[2]["data"]["detail"] == "failed"
