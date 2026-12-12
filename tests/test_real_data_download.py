import unittest
from unittest.mock import patch

from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import DataSourceNode


class TestRealSatelliteAssetDownload(unittest.TestCase):
    def test_stac_scene_downloads_an_asset_and_exposes_local_artifact(self):
        stac_response = {
            "features": [{
                "id": "scene-1",
                "geometry": {"type": "Polygon", "coordinates": []},
                "bbox": [77.0, 28.0, 77.2, 28.2],
                "properties": {"datetime": "2024-01-01T00:00:00Z", "eo:cloud_cover": 4},
                "assets": {
                    "rendered_preview": {
                        "href": "https://example.test/scene.png",
                        "type": "image/png",
                        "roles": ["overview"],
                        "title": "Rendered preview",
                    },
                    "product-metadata": {
                        "href": "https://example.test/scene.xml",
                        "type": "application/xml",
                        "roles": ["metadata"],
                    },
                },
            }]
        }
        manifest = {
            "asset_id": "asset-1",
            "path": "D:/projects/demo/data/raw/asset-1_scene.png",
            "filename": "scene-1_rendered_preview.png",
            "size_bytes": 1234,
            "media_type": "image/png",
            "status": "verified",
        }
        ctx = ExecutionContext(
            job_id="job-1",
            run_id="run-1",
            node_id="data-1",
            work_dir=".",
            metadata={"project_id": "demo"},
        )

        progress_events = []

        def fake_download(*args, **kwargs):
            progress_events.append(kwargs["progress_callback"])
            kwargs["progress_callback"]({"status": "downloading", "downloaded_bytes": 512, "total_bytes": 1024, "percent": 50.0})
            kwargs["progress_callback"]({"status": "verified", "downloaded_bytes": 1024, "total_bytes": 1024, "percent": 100.0})
            return manifest

        with patch.object(DataSourceNode, "_http_json", return_value=stac_response), patch(
            "core.data_lake.download_asset", side_effect=fake_download
        ) as download:
            result = DataSourceNode().run(
                {},
                {
                    "source": "planetary_computer",
                    "collection": "sentinel-2-l2a",
                    "bbox": "77.0,28.0,77.2,28.2",
                    "limit": 1,
                    "download_assets": True,
                    "asset_key": "rendered_preview",
                },
                ctx,
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.metrics["assets_downloaded"], 1)
        self.assertEqual(result.outputs["downloaded_assets"][0]["asset_id"], "asset-1")
        feature_props = result.outputs["data"]["features"][0]["properties"]
        self.assertEqual(feature_props["downloaded_asset"]["filename"], "scene-1_rendered_preview.png")
        self.assertEqual(len(feature_props["asset_details"]), 1)
        self.assertEqual(len(progress_events), 1)
        self.assertTrue(any("50.00%" in entry["message"] for entry in ctx.logs))
        self.assertEqual(download.call_args.args[0], "demo")
        self.assertIn("scene.png", download.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
