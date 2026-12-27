# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import os
import tempfile
import unittest
import json
from unittest.mock import patch

import geopandas as gpd
from shapely.geometry import Point

from core.nodes.pipeline_nodes import LocalDataRasterNode, _read_vector_file


class _ExecutionContext:
    def log(self, message):
        pass


class TestLocalDataVector(unittest.TestCase):
    def test_local_data_node_reads_shapefile_with_pyogrio(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = os.path.join(temp_dir, "sample.shp")
            gpd.GeoDataFrame(
                {"name": ["test feature"]},
                geometry=[Point(-122.4, 37.8)],
                crs="EPSG:4326",
            ).to_file(path, engine="pyogrio")

            result = LocalDataRasterNode().run(
                {},
                {"file_path": path, "data_type": "auto"},
                _ExecutionContext(),
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.outputs["data"]["metrics"]["feature_count"], 1)

    def test_vector_reader_shows_install_instructions_when_pyogrio_is_unavailable(self):
        with patch.dict("sys.modules", {"pyogrio": None}):
            with self.assertRaisesRegex(RuntimeError, "pip install -r requirements.txt"):
                _read_vector_file("sample.shp")

    def test_local_data_node_combines_a_folder_of_geojson_files(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            for index in range(2):
                path = os.path.join(temp_dir, f"part_{index}.geojson")
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump({
                        "type": "FeatureCollection",
                        "features": [{
                            "type": "Feature",
                            "id": f"part-{index}",
                            "geometry": {"type": "Point", "coordinates": [77 + index, 28]},
                            "properties": {"part": index},
                        }],
                    }, handle)

            result = LocalDataRasterNode().run(
                {},
                {"file_path": temp_dir, "data_type": "vector"},
                _ExecutionContext(),
            )

        self.assertEqual(result.status, "success")
        self.assertEqual(result.metrics["file_count"], 2)
        self.assertEqual(result.metrics["feature_count"], 2)


if __name__ == "__main__":
    unittest.main()
