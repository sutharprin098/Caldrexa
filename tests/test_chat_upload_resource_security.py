# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Chat attachments must stay within bounded, project-scoped storage."""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend import server
from core.project_store import get_project_subdir


def test_chat_upload_streams_with_a_configured_limit_and_cleans_rejection(tmp_path: Path, monkeypatch):
    upload_dir = tmp_path / "uploads"
    monkeypatch.setattr(server, "UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("CALDREXA_MAX_CHAT_UPLOAD_BYTES", "1024")
    client = TestClient(server.app)

    rejected = client.post(
        "/api/chat/upload",
        files={"file": ("oversized.txt", b"x" * 1025, "text/plain")},
    )
    assert rejected.status_code == 413
    assert list(upload_dir.iterdir()) == []

    accepted = client.post(
        "/api/chat/upload",
        files={"file": ("small.txt", b"small", "text/plain")},
    )
    assert accepted.status_code == 200
    payload = accepted.json()
    assert payload["size_bytes"] == 5
    assert Path(payload["saved_path"]).read_bytes() == b"small"


def test_chat_attachment_paths_cannot_cross_project_or_exceed_image_budget(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CALDREXA_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setattr(server, "UPLOAD_DIR", str(tmp_path / "global_uploads"))
    project_a_uploads = Path(get_project_subdir("project_a", "uploads"))
    project_b_uploads = Path(get_project_subdir("project_b", "uploads"))
    foreign = project_b_uploads / "foreign.md"
    foreign.write_text("private project B content", encoding="utf-8")

    request = server.ChatMessageRequest(
        message="summarize this",
        project_id="project_a",
        attachments=[{"saved_path": str(foreign), "file_type": "document"}],
    )
    with pytest.raises(HTTPException) as denied:
        server._validate_chat_attachments(request)
    assert denied.value.status_code == 403

    oversized_image = project_a_uploads / "oversized.png"
    with oversized_image.open("wb") as handle:
        handle.truncate(24 * 1024 * 1024 + 1)
    image_request = server.ChatMessageRequest(
        message="describe this image",
        project_id="project_a",
        attachments=[{"saved_path": str(oversized_image), "file_type": "image"}],
    )
    with pytest.raises(HTTPException) as limited:
        server._validate_chat_attachments(image_request)
    assert limited.value.status_code == 413

    too_many = server.ChatMessageRequest(message="summarize", attachments=[{}] * 11)
    with pytest.raises(HTTPException) as count_limited:
        server._validate_chat_attachments(too_many)
    assert count_limited.value.status_code == 413


def test_substudio_upload_is_atomic_bounded_and_uses_unique_names(tmp_path: Path, monkeypatch):
    upload_dir = tmp_path / "substudio_uploads"
    monkeypatch.setattr(server, "UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("CALDREXA_MAX_UPLOAD_BYTES", "1024")
    monkeypatch.delenv("CALDREXA_API_TOKEN", raising=False)
    client = TestClient(server.app)

    active_content = client.post(
        "/api/substudio/upload-image",
        data={"node_id": "node-1"},
        files={"file": ("preview.html", b"<script>alert(1)</script>", "text/html")},
    )
    assert active_content.status_code == 415
    assert not upload_dir.exists() or list(upload_dir.iterdir()) == []

    rejected = client.post(
        "/api/substudio/upload-image",
        data={"node_id": "node-1"},
        files={"file": ("image.png", b"x" * 1025, "image/png")},
    )
    assert rejected.status_code == 413
    assert list(upload_dir.iterdir()) == []

    first = client.post(
        "/api/substudio/upload-image",
        data={"node_id": "node-1"},
        files={"file": ("image.png", b"first", "image/png")},
    )
    second = client.post(
        "/api/substudio/upload-image",
        data={"node_id": "node-2"},
        files={"file": ("image.png", b"second", "image/png")},
    )
    assert first.status_code == second.status_code == 200
    first_payload, second_payload = first.json(), second.json()
    assert first_payload["filename"] != second_payload["filename"]
    assert Path(first_payload["file_path"]).read_bytes() == b"first"
    assert Path(second_payload["file_path"]).read_bytes() == b"second"
    assert len(list(upload_dir.iterdir())) == 2


def test_data_upload_rejects_active_content_and_cleans_bounded_atomic_writes(tmp_path: Path, monkeypatch):
    upload_dir = tmp_path / "data_uploads"
    monkeypatch.setattr(server, "UPLOAD_DIR", str(upload_dir))
    monkeypatch.setenv("CALDREXA_MAX_UPLOAD_BYTES", "1024")
    with TestClient(server.app) as client:
        active_content = client.post(
            "/api/files/upload",
            files={"file": ("preview.svg", b"<svg onload='alert(1)'/>", "image/svg+xml")},
        )
        assert active_content.status_code == 415
        assert not upload_dir.exists() or list(upload_dir.iterdir()) == []

        oversized = client.post(
            "/api/files/upload",
            files={"file": ("measurements.csv", b"x" * 1025, "text/csv")},
        )
        assert oversized.status_code == 413
        assert list(upload_dir.iterdir()) == []

        first = client.post(
            "/api/files/upload",
            files={"file": ("measurements.csv", b"first", "text/csv")},
        )
        second = client.post(
            "/api/files/upload",
            files={"file": ("measurements.csv", b"second", "text/csv")},
        )
    assert first.status_code == second.status_code == 200
    first_payload, second_payload = first.json(), second.json()
    assert first_payload["filename"] != second_payload["filename"]
    assert Path(first_payload["file_path"]).read_bytes() == b"first"
    assert Path(second_payload["file_path"]).read_bytes() == b"second"
    assert len(list(upload_dir.iterdir())) == 2
