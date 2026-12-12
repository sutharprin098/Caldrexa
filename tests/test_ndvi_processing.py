import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import rasterio
from rasterio.transform import from_origin

from core.ndvi_processing import calculate_ndvi
from core.nodes.base import ExecutionContext


class TestRealNdviProcessing(unittest.TestCase):
    def test_ndvi_uses_bands_and_preserves_projected_crs(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as projects:
            transform = from_origin(500000, 3000040, 10, 10)
            paths = {}
            arrays = {
                "B04": np.full((8, 8), 200, dtype="uint16"),
                "B08": np.full((8, 8), 600, dtype="uint16"),
                "SCL": np.full((8, 8), 4, dtype="uint8"),
            }
            for key, array in arrays.items():
                path = os.path.join(tmp, f"{key}.tif")
                paths[key] = path
                with rasterio.open(
                    path,
                    "w",
                    driver="GTiff",
                    height=8,
                    width=8,
                    count=1,
                    dtype=array.dtype,
                    crs="EPSG:32643",
                    transform=transform,
                ) as dst:
                    dst.write(array, 1)

            with patch.dict(os.environ, {"CALDREXA_PROJECTS_DIR": projects}):
                result = calculate_ndvi(
                    {
                        "scene_id": "real-scene",
                        "raster_assets": {key: {"path": path, "asset_key": key} for key, path in paths.items()},
                    },
                    {"project_id": "ndvi-test"},
                    ExecutionContext("job", "run", "node", tmp, metadata={"project_id": "ndvi-test"}),
                )

            self.assertEqual(result["metrics"]["mean_ndvi"], 0.5)
            self.assertEqual(result["metrics"]["crs"], "EPSG:32643")
            self.assertEqual(result["metrics"]["resolution_m"], [10.0, 10.0])
            self.assertTrue(result["metrics"]["real_data"])
            self.assertTrue(os.path.exists(result["metrics"]["output_path"]))
            with rasterio.open(result["metrics"]["output_path"]) as output:
                self.assertEqual(str(output.crs), "EPSG:32643")
                self.assertEqual(output.count, 1)
                self.assertEqual(float(output.read(1).mean()), 0.5)

    def test_ndvi_rejects_metadata_without_required_rasters(self):
        with self.assertRaisesRegex(ValueError, "B04, B08"):
            calculate_ndvi(
                {"features": [{"properties": {"cloud_cover": 5}}]},
                {"project_id": "ndvi-test"},
                ExecutionContext("job", "run", "node", ".", metadata={"project_id": "ndvi-test"}),
            )


if __name__ == "__main__":
    unittest.main()
