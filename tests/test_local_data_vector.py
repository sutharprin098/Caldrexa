import os
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
