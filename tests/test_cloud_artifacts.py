# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from core.cloud_artifacts import publish_run_status
from core.queue.remote_store import RemoteQueue


class _FakeRedis:
    def __init__(self):
        self.hashes = {}
        self.values = {}
        self.lists = {}

    def hset(self, key, mapping=None, **kwargs):
        self.hashes.setdefault(key, {}).update(mapping or kwargs)

    def set(self, key, value):
        self.values[key] = value

    def get(self, key):
        return self.values.get(key)

    def hget(self, key, field):
        return self.hashes.get(key, {}).get(field)

    def exists(self, key):
        return int(key in self.hashes)

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)


class TestCloudArtifacts(unittest.TestCase):
    def test_publish_rewrites_worker_paths_and_snapshot_urls(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            raster_path = os.path.join(temp_dir, "ndvi.tif")
            with open(raster_path, "wb") as handle:
                handle.write(b"real raster bytes")
            status = {
                "run_id": "run_demo",
                "status": "completed",
                "jobs": [{
                    "node_id": "dashboard",
                    "result": {"outputs": {"dashboard": {
                        "project_id": "p1",
                        "raster_layer": {"filename": "ndvi.tif", "path": raster_path},
                        "raster_meta": {"path": raster_path},
                    }}},
                }],
            }
            uploaded = []

            def fake_upload(local_path, object_path, bucket="caldrexa-exports"):
                item = {"bucket": bucket, "path": object_path, "size_bytes": os.path.getsize(local_path), "sha256": "demo"}
                uploaded.append((local_path, item))
                return item

            with patch("core.cloud_artifacts.upload_file", side_effect=fake_upload), patch(
                "core.cloud_artifacts.save_snapshot"
            ) as save_snapshot:
                published = publish_run_status(status, "p1", "run_demo")

            self.assertEqual(len(uploaded), 1)
            save_snapshot.assert_called_once()
            snapshot = save_snapshot.call_args.args[1]
            self.assertTrue(snapshot["raster_layer"]["url"].startswith("/api/cloud/raster/preview?"))
            self.assertTrue(snapshot["raster_layer"]["tile_url"].startswith("/api/cloud/raster/tiles/"))
            self.assertIsNone(snapshot["raster_layer"]["path"])
            self.assertIsNone(snapshot["raster_meta"]["path"])
            self.assertEqual(published["cloud_artifacts"]["files"][0]["size_bytes"], len(b"real raster bytes"))

    def test_remote_queue_tracks_latest_run_by_project(self):
        queue = RemoteQueue.__new__(RemoteQueue)
        queue.redis = _FakeRedis()
        run_id = queue.enqueue_pipeline([], [], {"project_id": "project-7"})
        latest = queue.get_latest_run_for_project("project-7")
        self.assertEqual(latest["run_id"], run_id)
        self.assertEqual(latest["status"], "queued")

    def test_remote_queue_protects_provider_credentials_before_redis_persistence(self):
        queue = RemoteQueue.__new__(RemoteQueue)
        queue.redis = _FakeRedis()
        nodes = [{"id": "data-1", "type": "data_source", "data": {"config": {"OPENAQ_API_KEY": "private-provider-key"}}}]
        protected = [{"id": "data-1", "type": "data_source", "data": {"config": {"OPENAQ_API_KEY": "{{OPENAQ_API_KEY}}"}}}]
        with patch("core.secrets_vault.protect_workflow_secrets", return_value={"nodes": protected}):
            run_id = queue.enqueue_pipeline(nodes, [], {"project_id": "project-7"})
        payload = json.loads(queue.redis.hget(queue._key(run_id), "payload"))
        self.assertNotIn("private-provider-key", json.dumps(payload))
        self.assertEqual(payload["nodes"], protected)

    def test_remote_queue_persists_refreshed_ciphertext_context(self):
        queue = RemoteQueue.__new__(RemoteQueue)
        queue.redis = _FakeRedis()
        run_id = queue.enqueue_pipeline([], [], {"gateway_owner": "user@example.com", "gateway_session": "v1.old-ciphertext"})
        self.assertTrue(queue.update_run_context(run_id, {
            "gateway_owner": "user@example.com", "gateway_session": "v1.refreshed-ciphertext",
        }))
        payload = json.loads(queue.redis.hget(queue._key(run_id), "payload"))
        self.assertEqual(payload["context"]["gateway_session"], "v1.refreshed-ciphertext")
        self.assertNotIn("access_token", json.dumps(payload))


if __name__ == "__main__":
    unittest.main()
