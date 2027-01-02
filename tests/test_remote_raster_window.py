# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Exercise GDAL range reads against an HTTP origin in a separate process."""
from http.server import BaseHTTPRequestHandler, HTTPServer
from multiprocessing import get_context

import numpy as np
import pytest
import rasterio
from rasterio.warp import transform_bounds
from rasterio.transform import from_origin

from core import data_lake


def _serve_raster(path, ranges, pipe):
    data = path.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()

        def do_GET(self):
            header = self.headers.get("Range")
            subset = data
            if ranges and header:
                start, end = map(int, header.removeprefix("bytes=").split("-"))
                end = min(end, len(data) - 1)
                subset = data[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            else:
                self.send_response(200)
            pipe.send((header, len(subset)))
            self.send_header("Content-Length", str(len(subset)))
            self.end_headers()
            self.wfile.write(subset)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        pipe.send(server.server_port)
        server.serve_forever()


@pytest.mark.parametrize("ranges", [True, False])
def test_window_range_origin(tmp_path, monkeypatch, ranges):
    monkeypatch.setattr(data_lake, "get_project_root", lambda project: str(tmp_path))
    monkeypatch.setenv("CALDREXA_API_HOST_ALLOWLIST", "127.0.0.1")
    path = tmp_path / "source.tif"
    transform = from_origin(0, 102400, 100, 100)
    pixels = np.arange(1024 ** 2, dtype="int32").reshape(1024, 1024)
    with rasterio.open(path, "w", driver="GTiff", width=1024, height=1024,
                       count=1, dtype="int32", tiled=True, blockxsize=128, blockysize=128,
                       crs="EPSG:3857", transform=transform) as dst:
        dst.write(pixels, 1)
    bbox = transform_bounds("EPSG:3857", "EPSG:4326", 51001, 51101, 51201, 51299)
    ctx = get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_serve_raster, args=(path, ranges, writer))
    process.start()
    try:
        assert reader.poll(60), f"HTTP fixture subprocess did not start (exit code {process.exitcode})"
        url = f"http://127.0.0.1:{reader.recv()}/source.tif?token=test"
        if not ranges:
            with pytest.raises(rasterio.errors.RasterioIOError):
                data_lake.download_asset_window("test", url, bbox)
            assert not list(tmp_path.rglob("*.part"))
            return
        monkeypatch.setenv("CALDREXA_MAX_PROJECT_DISK_MB", "1")
        monkeypatch.setattr(data_lake, "_project_disk_usage_bytes", lambda project_id: 1024 * 1024)
        with pytest.raises(data_lake.ResourceBudgetExceeded, match="project disk budget"):
            data_lake.download_asset_window("test", url, bbox)
        # Dataset inspection may perform a small header range read before the
        # projected disk budget is known. Keep that rejected attempt separate
        # from the successful asset's recorded byte total.
        while reader.poll():
            reader.recv()
        monkeypatch.setattr(data_lake, "_project_disk_usage_bytes", lambda project_id: 0)
        manifest = data_lake.download_asset_window("test", url, bbox)
        with rasterio.open(manifest["path"]) as src:
            np.testing.assert_array_equal(src.read(1), pixels[511:513, 510:513])
            assert src.transform == transform * transform.translation(510, 511)
        transfers = []
        while reader.poll():
            transfers.append(reader.recv())
        assert transfers and all(header for header, _ in transfers)
        transferred_bytes = sum(size for _, size in transfers)
        assert transferred_bytes < path.stat().st_size
        assert manifest["network_bytes_measured"] is True
        assert manifest["network_bytes_transferred"] == transferred_bytes
    finally:
        process.terminate()
        process.join()
        reader.close()
        writer.close()

