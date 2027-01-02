# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json

from scripts import validate_studio_prompt_campaign as campaign


def test_prompt_resume_requires_persistence_evidence_for_synthesized_flows():
    assert not campaign._prompt_evidence_complete({"ok": True, "action": "synthesize_flow"})
    assert not campaign._prompt_evidence_complete({
        "ok": True, "action": "synthesize_flow", "persistence_ok": True,
        "flow_status": 200, "persisted_node_count": 3,
    })
    assert campaign._prompt_evidence_complete({
        "ok": True, "action": "synthesize_flow", "persistence_ok": True,
        "persisted_project_id": "project-1", "flow_status": 200, "persisted_node_count": 3,
    })


def test_prompt_resume_still_accepts_non_flow_results_with_explicit_pass():
    assert campaign._prompt_evidence_complete({"ok": True, "action": "reply", "persistence_ok": True})
    assert not campaign._prompt_evidence_complete({"ok": True, "action": "reply"})


def test_artifact_writer_retries_transient_windows_replace_lock(monkeypatch, tmp_path):
    destination = tmp_path / "campaign.json"
    real_replace = campaign.os.replace
    calls = []

    def replace_with_transient_lock(source, target):
        calls.append((source, target))
        if len(calls) < 3:
            raise PermissionError("transient Windows file lock")
        return real_replace(source, target)

    monkeypatch.setattr(campaign.os, "replace", replace_with_transient_lock)
    monkeypatch.setattr(campaign.time, "sleep", lambda _: None)

    campaign._write_artifact(destination, {"completed": 93, "campaign_status": "running"})

    assert json.loads(destination.read_text(encoding="utf-8")) == {
        "completed": 93,
        "campaign_status": "running",
    }
    assert len(calls) == 3
    assert not list(tmp_path.glob("*.tmp"))


def test_artifact_writer_keeps_recovery_file_if_replace_stays_locked(monkeypatch, tmp_path):
    destination = tmp_path / "campaign.json"

    def always_locked(*_args):
        raise PermissionError("persistent Windows file lock")

    monkeypatch.setattr(campaign.os, "replace", always_locked)
    monkeypatch.setattr(campaign.time, "sleep", lambda _: None)

    try:
        campaign._write_artifact(destination, {"completed": 93})
    except PermissionError:
        pass
    else:
        raise AssertionError("persistent replace failure should remain visible")

    recovery_files = list(tmp_path.glob(".*.tmp"))
    assert len(recovery_files) == 1
    assert json.loads(recovery_files[0].read_text(encoding="utf-8")) == {"completed": 93}
