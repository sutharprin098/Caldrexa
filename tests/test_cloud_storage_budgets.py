# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Budgeted, project-isolated cloud object downloads and approval resume."""
from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace

from core.queue.job_store import JobStore
from core.queue.worker import CaldrexaWorker


class _Body:
    def __init__(self, chunks: list[bytes]):
        self._chunks = chunks
        self.closed = False

    def iter_chunks(self, chunk_size: int):
        yield from self._chunks

    def close(self):
        self.closed = True


def test_large_cloud_object_waits_for_exact_user_approval_then_downloads_to_project(tmp_path: Path, monkeypatch):
    size = 2 * 1024 * 1024
    body = _Body([b"a" * 1024 * 1024, b"b" * 1024 * 1024])
    calls = []

    class _S3:
        def head_object(self, **kwargs):
            calls.append(("head", kwargs))
            return {"ContentLength": size}

        def get_object(self, **kwargs):
            calls.append(("get", kwargs))
            return {"Body": body}

    fake_boto3 = SimpleNamespace(client=lambda *args, **kwargs: _S3())
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setenv("CALDREXA_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("CALDREXA_MAX_DOWNLOAD_MB", "1")
    monkeypatch.setenv("CALDREXA_MAX_PROJECT_DISK_MB", "10")

    store = JobStore(db_path=str(tmp_path / "jobs.sqlite"))
    workflow = [{
        "id": "download",
        "type": "data",
        "data": {"node_type": "data", "config": {
            "adapter": "cloud_storage",
            "storage_provider": "aws_s3",
            "bucket": "large-bucket",
            "object_key": "scenes/model.bin",
            "AWS_ACCESS_KEY_ID": "test-access",
            "AWS_SECRET_ACCESS_KEY": "test-secret",
        }},
    }]
    run_id = store.enqueue_pipeline(workflow, [], {
        "project_id": "project_a",
        # User-supplied run context cannot forge the worker's one-use approval.
        "_resource_budget_approval": {
            "project_id": "project_a", "provider": "aws_s3", "bucket": "large-bucket",
            "object_key": "scenes/model.bin", "requested_bytes": size,
        },
    })
    worker = CaldrexaWorker(store=store, worker_tags=["default"], work_dir=str(tmp_path / "worker"))

    assert worker.run_once()
    waiting = store.get_run_status(run_id)
    assert waiting["status"] == "waiting"
    job = waiting["jobs"][0]
    assert job["result"]["outputs"]["wait"]["mode"] == "approval"
    assert job["result"]["outputs"]["wait"]["budget_details"]["requested_bytes"] == size
    assert calls == [("head", {"Bucket": "large-bucket", "Key": "scenes/model.bin"})]

    assert store.resume_run(run_id, job["resume_token"])
    assert worker.run_once()
    completed = store.get_run_status(run_id)
    assert completed["status"] == "completed", completed["jobs"][0].get("error")
    result = completed["jobs"][0]["result"]
    output = result["outputs"]["data"]
    assert output["metrics"]["transferred_bytes"] == size
    assert Path(output["file_path"]).is_relative_to(tmp_path / "projects" / "project_a" / "data" / "cloud_objects")
    assert Path(output["file_path"]).stat().st_size == size
    assert body.closed
    assert [call[0] for call in calls] == ["head", "head", "get"]


def test_cloud_object_transfer_stops_at_stream_limit_and_removes_partial_file(tmp_path: Path, monkeypatch):
    from core.data_lake import ResourceBudgetExceeded
    from core.nodes.base import ExecutionContext
    from core.universal_data_engine import _save_cloud_chunks

    monkeypatch.setenv("CALDREXA_PROJECTS_DIR", str(tmp_path / "projects"))
    monkeypatch.setenv("CALDREXA_MAX_DOWNLOAD_MB", "1")
    monkeypatch.setenv("CALDREXA_MAX_PROJECT_DISK_MB", "10")
    project_data = tmp_path / "projects" / "project_b" / "data"
    dest_dir = project_data / "cloud_objects"
    dest_dir.mkdir(parents=True)
    target = dest_dir / "large-object.bin"
    ctx = ExecutionContext("job", "run", "node", str(tmp_path), metadata={"project_id": "project_b"})

    try:
        _save_cloud_chunks([b"x" * 1024 * 1024, b"y"], str(target), ctx)
    except ResourceBudgetExceeded as exc:
        assert exc.needs_approval
        assert exc.budget_details["requested_bytes"] == 1024 * 1024 + 1
    else:
        raise AssertionError("oversized streamed object was not stopped")
    assert not target.exists()
    assert not list(dest_dir.glob("*.part"))


def test_azure_blob_listing_consumes_only_the_bounded_page(tmp_path: Path, monkeypatch):
    from core.nodes.base import ExecutionContext
    from core.universal_data_engine import run_cloud_storage

    consumed = []
    page_size = []

    class _Container:
        def list_blobs(self, **kwargs):
            page_size.append(kwargs["results_per_page"])
            for index in range(10000):
                consumed.append(index)
                yield SimpleNamespace(name=f"object-{index}", size=100 + index)

    class _Service:
        def get_container_client(self, bucket):
            assert bucket == "test-container"
            return _Container()

    blob_module = types.ModuleType("azure.storage.blob")
    blob_module.BlobServiceClient = SimpleNamespace(from_connection_string=lambda value: _Service())
    storage_module = types.ModuleType("azure.storage")
    storage_module.blob = blob_module
    azure_module = types.ModuleType("azure")
    azure_module.storage = storage_module
    monkeypatch.setitem(sys.modules, "azure", azure_module)
    monkeypatch.setitem(sys.modules, "azure.storage", storage_module)
    monkeypatch.setitem(sys.modules, "azure.storage.blob", blob_module)

    ctx = ExecutionContext("job", "run", "node", str(tmp_path), metadata={"project_id": "project_c"})
    result = run_cloud_storage({
        "storage_provider": "azure_blob",
        "bucket": "test-container",
        "prefix": "scenes/",
        "limit": 3,
        "AZURE_STORAGE_CONNECTION_STRING": "test-only",
    }, ctx)
    assert result.status == "success"
    assert len(result.outputs["data"]["objects"]) == 3
    assert consumed == [0, 1, 2]
    assert page_size == [3]
