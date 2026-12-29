# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import unittest
import os
import tempfile
from unittest.mock import patch

import numpy as np
import rasterio
from rasterio.transform import from_bounds

from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import DataSourceNode


class TestRealSatelliteAssetDownload(unittest.TestCase):
    def test_verified_geotiff_exposes_a_real_raster_overlay(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "scene_preview.tif")
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                height=8,
                width=10,
                count=1,
                dtype="float32",
                crs="EPSG:4326",
                transform=from_bounds(77.0, 28.0, 77.2, 28.16, 10, 8),
            ) as dst:
                dst.write(np.ones((1, 8, 10), dtype=np.float32))

            layer = DataSourceNode._raster_layer_from_download(
                {"path": path, "filename": "scene_preview.tif", "asset_id": "asset-1", "size_bytes": os.path.getsize(path), "status": "verified"},
                "2024-01-01T00:00:00Z",
            )

        self.assertIsNotNone(layer)
        self.assertEqual(layer["bounds"], [[77.0, 28.0], [77.2, 28.16]])
        self.assertEqual(layer["width"], 10)
        self.assertEqual(layer["height"], 8)
        self.assertTrue(layer["verified"])
        self.assertIn("/api/raster/preview?path=", layer["url"])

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

    def test_dem_boundary_downloads_all_tiles_and_exposes_mosaic(self):
        stac_response = {
            "features": [
                {
                    "id": "dem-tile-a",
                    "geometry": None,
                    "bbox": [77.0, 28.0, 77.1, 28.1],
                    "properties": {},
                    "assets": {"data": {"href": "https://example.test/a.tif", "type": "image/tiff"}},
                },
                {
                    "id": "dem-tile-b",
                    "geometry": None,
                    "bbox": [77.1, 28.0, 77.2, 28.1],
                    "properties": {},
                    "assets": {"data": {"href": "https://example.test/b.tif", "type": "image/tiff"}},
                },
            ]
        }
        manifests = [
            {"asset_id": "tile-a", "path": "D:/tmp/tile-a.tif", "filename": "tile-a.tif", "size_bytes": 10, "status": "verified"},
            {"asset_id": "tile-b", "path": "D:/tmp/tile-b.tif", "filename": "tile-b.tif", "size_bytes": 20, "status": "verified"},
        ]
        mosaic = {"asset_id": "boundary-mosaic", "path": "D:/tmp/boundary-mosaic.tif", "filename": "boundary-mosaic.tif", "size_bytes": 30, "status": "verified"}
        ctx = ExecutionContext("job-2", "run-2", "data-2", ".", metadata={"project_id": "demo"})

        with patch.object(DataSourceNode, "_http_json", return_value=stac_response), \
             patch("core.data_lake.list_manifests", return_value=[]), \
             patch("core.data_lake.download_asset_window", side_effect=manifests) as download, \
             patch("core.data_lake.mosaic_raster_assets", return_value=mosaic) as make_mosaic, \
             patch.object(DataSourceNode, "_raster_layer_from_download", side_effect=[{"filename": "a.tif"}, {"filename": "b.tif"}, {"filename": "boundary-mosaic.tif"}]):
            result = DataSourceNode().run({}, {
                "source": "planetary_computer",
                "collection": "cop-dem-glo-30",
                "bbox": "77.0,28.0,77.2,28.1",
                "limit": 1,
                "max_downloads": "1",
                "download_assets": True,
                "asset_key": "preview",
                "project_id": "demo",
            }, ctx)

        self.assertEqual(result.status, "success")
        self.assertEqual(download.call_count, 2)
        self.assertEqual(make_mosaic.call_count, 1)
        self.assertEqual(make_mosaic.call_args.args[1], manifests)
        self.assertEqual(result.outputs["data"]["mosaic_layer"]["filename"], "boundary-mosaic.tif")
        self.assertEqual(result.outputs["raster_layer"]["filename"], "boundary-mosaic.tif")
        self.assertEqual(result.metrics["assets_downloaded"], 3)

    def test_dem_refuses_incomplete_coverage_before_downloading(self):
        response = {"features": [{"id": str(i), "properties": {}} for i in range(5)]}
        ctx = ExecutionContext("job", "run", "data", ".", metadata={"project_id": "demo"})
        with patch.object(DataSourceNode, "_http_json", return_value=response), \
             patch("core.data_lake.download_asset") as download:
            with self.assertRaisesRegex(ValueError, "exceeding the download limit"):
                DataSourceNode().run({}, {
                    "source": "planetary_computer", "collection": "cop-dem-glo-30",
                    "bbox": "77,28,79,30", "download_assets": True, "project_id": "demo",
                }, ctx)
            download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
