# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
from io import BytesIO
import os
import tempfile
import unittest

import numpy as np
import rasterio
from rasterio.transform import from_bounds
from PIL import Image

from core.raster_renderer import render_raster_preview_png, render_raster_tile_png


class TestRasterRenderer(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.raster_path = os.path.join(self.temp_dir.name, "sample.tif")
        values = np.arange(100, dtype=np.float32).reshape((10, 10))
        with rasterio.open(
            self.raster_path,
            "w",
            driver="GTiff",
            height=10,
            width=10,
            count=1,
            dtype=values.dtype,
            crs="EPSG:4326",
            transform=from_bounds(-1, -1, 1, 1, 10, 10),
        ) as dataset:
            dataset.write(values, 1)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_preview_renders_a_png(self):
        image = Image.open(BytesIO(render_raster_preview_png(self.raster_path, max_dim=128)))
        self.assertEqual(image.format, "PNG")
        self.assertLessEqual(max(image.size), 128)

    def test_xyz_tile_renders_256_pixel_png_for_raster_bounds(self):
        image = Image.open(BytesIO(render_raster_tile_png(self.raster_path, z=8, x=128, y=128)))
        self.assertEqual(image.format, "PNG")
        self.assertEqual(image.size, (256, 256))
        self.assertGreater(np.asarray(image.getchannel("A")).max(), 0)


if __name__ == "__main__":
    unittest.main()
