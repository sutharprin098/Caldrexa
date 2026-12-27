# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
import tempfile
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rasterio
from rasterio.transform import from_origin
from core.nodes.base import ExecutionContext
from core.nodes.pipeline_nodes import LocalDataRasterNode

with tempfile.TemporaryDirectory() as td:
    path = Path(td) / "sample.tif"
    with rasterio.open(path, "w", driver="GTiff", width=64, height=64, count=1, dtype="float32", crs="EPSG:4326", transform=from_origin(72, 23, 0.01, 0.01)) as dst:
        import numpy as np
        dst.write(np.ones((64,64), dtype="float32"), 1)
    ctx = ExecutionContext(run_id="raster-check", job_id="raster-check", node_id="local", work_dir=td)
    result = LocalDataRasterNode().run({}, {"file_path": str(path)}, ctx)
    print(result.status, result.summary, result.metrics)
    raise SystemExit(0 if result.status == "success" and result.outputs.get("data", {}).get("raster_layer") else 1)
