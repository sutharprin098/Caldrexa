# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Comprehensive tests for the Universal Data Integration Engine & Registry."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import types
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.agent_tools import AgentToolRegistry
from core.data_source_registry import (
    CATALOG_SOURCE_CAPABILITIES,
    CLOUD_STORAGE_BACKENDS,
    DATABASE_BACKENDS,
    SUPPORTED_PROTOCOLS,
    DataSourceRegistry,
)
from core.nodes.base import ExecutionContext, NodeRegistry
from core.nodes.pipeline_nodes import DataNode
from core.universal_data_engine import UniversalDataEngine, _validate_read_only_sql, run_extended_database, select_bands_dynamically


@pytest.mark.parametrize("sql", ["UPDATE samples SET x=1", "DELETE FROM samples", "SELECT 1; DROP TABLE samples", "SELECT 1; -- stacked\nUPDATE samples SET x=1"])
def test_data_node_sql_guard_rejects_writes_and_stacked_statements(sql, monkeypatch, tmp_path):
    from core import universal_data_engine as ude

    def credential_must_not_be_read(*args):
        pytest.fail("credential lookup must happen only after SQL validation")

    monkeypatch.setattr(ude, "_resolve_credential", credential_must_not_be_read)
    result = run_extended_database({"db_provider": "postgresql", "sql": sql}, ExecutionContext(run_id="r", job_id="j", node_id="n", work_dir=str(tmp_path)))
    assert result.status == "failed"


def test_read_only_sql_guard_allows_query_semicolons_in_literals_and_comments():
    assert _validate_read_only_sql("SELECT ';' AS value; -- trailing comment") == "SELECT ';' AS value; -- trailing comment"
    assert _validate_read_only_sql("WITH rows AS (SELECT 1) SELECT * FROM rows")


def test_postgresql_data_query_uses_read_only_transaction(monkeypatch, tmp_path):
    calls = []

    class Cursor:
        description = [("value",)]
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, sql): calls.append(("sql", sql))
        def fetchmany(self, limit): calls.append(("fetchmany", limit)); return [{"value": 3}]

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def set_session(self, **kwargs): calls.append(("session", kwargs))
        def cursor(self, **kwargs): calls.append(("cursor", kwargs)); return Cursor()
        def rollback(self): calls.append(("rollback",))

    pg = types.ModuleType("psycopg2")
    pg.connect = lambda *args, **kwargs: (calls.append(("connect", args, kwargs)) or Connection())
    pg.extras = types.SimpleNamespace(RealDictCursor=object())
    monkeypatch.setitem(sys.modules, "psycopg2", pg)
    monkeypatch.setitem(sys.modules, "psycopg2.extras", pg.extras)
    result = run_extended_database(
        {"db_provider": "postgresql", "POSTGRES_URL": "postgres://example/db", "sql": "SELECT 3"},
        ExecutionContext(run_id="r", job_id="j", node_id="n", work_dir=str(tmp_path)),
    )

    assert result.status == "success"
    assert calls[0][2]["options"] == "-c statement_timeout=30000"
    assert ("session", {"readonly": True, "autocommit": False}) in calls
    assert ("fetchmany", 2000) in calls
    assert ("rollback",) in calls


def test_mysql_data_query_starts_read_only_transaction_and_rolls_back(monkeypatch, tmp_path):
    calls = []

    class Cursor:
        description = [("value",)]
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def execute(self, sql): calls.append(("sql", sql))
        def fetchmany(self, limit): calls.append(("fetchmany", limit)); return [{"value": 4}]

    class Connection:
        def cursor(self): return Cursor()
        def rollback(self): calls.append(("rollback",))
        def close(self): calls.append(("close",))

    mysql = types.ModuleType("pymysql")
    mysql.connect = lambda **kwargs: (calls.append(("connect", kwargs)) or Connection())
    mysql.cursors = types.SimpleNamespace(DictCursor=object())
    monkeypatch.setitem(sys.modules, "pymysql", mysql)
    result = run_extended_database(
        {"db_provider": "mysql", "MYSQL_URL": "mysql://user:pass@example/db", "sql": "SELECT 4"},
        ExecutionContext(run_id="r", job_id="j", node_id="n", work_dir=str(tmp_path)),
    )

    assert result.status == "success"
    assert ("sql", "START TRANSACTION READ ONLY") in calls
    assert ("sql", "SELECT 4") in calls
    assert ("fetchmany", 2000) in calls
    assert ("rollback",) in calls and ("close",) in calls
    connection_options = calls[0][1]
    assert connection_options["connect_timeout"] == 8
    assert connection_options["read_timeout"] == 30


def test_single_universal_data_node_and_full_provider_coverage():
    NodeRegistry.load_builtins()
    catalog_types = {item["node_type"] for item in NodeRegistry.get_catalog(include_extended=True)}
    assert catalog_types == {"trigger", "data", "storage", "processing", "logic", "output"}

    expected_providers = {
        # Satellite
        "planetary_computer", "aws_earth_search", "copernicus_dataspace", "nasa_earthdata",
        "gee", "opentopography", "sentinel_hub", "usgs_earthexplorer",
        # GIS & Vector
        "openstreetmap", "overture_maps", "geoboundaries", "natural_earth",
        "hydrosheds", "worldpop", "geofabrik",
        # Climate & Monitoring
        "open_meteo", "usgs_feeds", "nasa_firms", "nasa_eonet",
        "ecmwf", "noaa", "openaq", "nasa_power", "glofas",
        # Commercial Satellite
        "planet", "maxar", "airbus", "iceye", "capella_space", "blacksky",
    }
    assert expected_providers.issubset(set(CATALOG_SOURCE_CAPABILITIES.keys()))
    assert {"postgresql", "postgis", "mysql", "sqlite", "mongodb", "supabase"}.issubset(set(DATABASE_BACKENDS))
    assert {"aws_s3", "azure_blob", "gcs", "minio"}.issubset(set(CLOUD_STORAGE_BACKENDS))
    assert {"rest", "stac", "wms", "wfs", "wcs", "wmts", "ogc_api", "arcgis_rest", "websocket", "custom_api", "private_server"}.issubset(set(SUPPORTED_PROTOCOLS))


def test_global_feeds_do_not_require_bbox():
    reg = DataSourceRegistry()
    for src in ("usgs_feeds", "nasa_eonet", "geoboundaries", "natural_earth", "worldpop", "geofabrik", "overture_maps", "nasa_earthdata", "ecmwf", "noaa"):
        v = reg.validate_config({"source": src}, strict_runtime=True)
        assert v["valid"] is True, f"{src} unexpectedly failed without bbox: {v['errors']}"
        assert "bbox" not in v["missing_params"]


def test_dynamic_band_selection_adapts_to_discovered_assets():
    s2_assets = {"B02": {}, "B03": {}, "B04": {}, "B08": {}, "B11": {}, "B12": {}, "SCL": {}}
    ndvi_s2 = select_bands_dynamically(s2_assets, "Calculate NDVI vegetation health")
    assert ndvi_s2["selected_mapping"]["red"] == "B04"
    assert ndvi_s2["selected_mapping"]["nir"] == "B08"

    landsat_assets = {"blue": {}, "green": {}, "red": {}, "nir08": {}, "swir16": {}, "lwir11": {}, "qa_pixel": {}}
    ndwi_ls = select_bands_dynamically(landsat_assets, "Surface water flood NDWI")
    assert ndwi_ls["selected_mapping"]["green"] == "green"
    assert ndwi_ls["selected_mapping"]["nir"] == "nir08"


def test_local_extended_formats_real_files(tmp_path: Path):
    ctx = ExecutionContext(run_id="t1", job_id="j1", node_id="n1", work_dir=str(tmp_path))
    node = DataNode()

    # 1. GeoJSON
    gj = tmp_path / "pts.geojson"
    gj.write_text(json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [77.2, 28.6]}, "properties": {"mag": 4.2}}]}), encoding="utf-8")
    r_gj = node.run({}, {"adapter": "local", "file_path": str(gj)}, ctx)
    assert r_gj.status == "success" and r_gj.metrics["feature_count"] == 1

    # 2. HDF5 (.h5)
    import h5py
    import numpy as np
    h5_path = tmp_path / "sensor.h5"
    with h5py.File(h5_path, "w") as hf:
        hf.create_dataset("radiance", data=np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32))
    r_h5 = node.run({}, {"adapter": "local", "file_path": str(h5_path)}, ctx)
    assert r_h5.status == "success"
    assert r_h5.metrics["dataset_count"] == 1
    assert r_h5.metrics["mean"] == pytest.approx(2.5)

    # 3. NetCDF (.nc via scipy or h5py)
    nc_path = tmp_path / "climate.nc"
    with h5py.File(nc_path, "w") as hf:
        hf.create_dataset("temp", data=np.array([295.0, 297.0], dtype=np.float32))
    r_nc = node.run({}, {"adapter": "local", "file_path": str(nc_path)}, ctx)
    assert r_nc.status == "success"

    # 4. GeoParquet (.geoparquet)
    import geopandas as gpd
    from shapely.geometry import Point
    gpq_path = tmp_path / "sites.geoparquet"
    gdf = gpd.GeoDataFrame({"name": ["A", "B"], "geometry": [Point(77.1, 28.5), Point(77.3, 28.7)]}, crs="EPSG:4326")
    gdf.to_parquet(gpq_path)
    r_gpq = node.run({}, {"adapter": "local", "file_path": str(gpq_path)}, ctx)
    assert r_gpq.status == "success"
    assert r_gpq.metrics["feature_count"] == 2

    # 5. Binary LAS 1.2 LiDAR written by laspy (.las)
    import laspy
    las_path = tmp_path / "scan.las"
    las_header = laspy.LasHeader(point_format=3, version="1.2")
    las_header.scales = np.array([0.01, 0.01, 0.01])
    las_header.offsets = np.array([0.0, 0.0, 0.0])
    cloud = laspy.LasData(las_header)
    cloud.x = np.array([77.1, 77.2])
    cloud.y = np.array([28.6, 28.7])
    cloud.z = np.array([210.0, 250.0])
    cloud.write(las_path)
    r_las = node.run({}, {"adapter": "local", "file_path": str(las_path)}, ctx)
    assert r_las.status == "success"
    assert r_las.metrics["point_count"] == 2


def test_local_laz_reads_real_lazrs_compressed_points(tmp_path: Path):
    import laspy
    import numpy as np

    ctx = ExecutionContext(run_id="laz", job_id="laz", node_id="laz", work_dir=str(tmp_path))
    node = DataNode()
    header = laspy.LasHeader(point_format=3, version="1.2")
    header.scales = np.array([0.01, 0.01, 0.01])
    header.offsets = np.array([0.0, 0.0, 0.0])
    cloud = laspy.LasData(header)
    cloud.x = np.array([77.1, 77.2])
    cloud.y = np.array([28.5, 28.6])
    cloud.z = np.array([210.0, 250.0])
    path = tmp_path / "compressed.laz"
    cloud.write(path, do_compress=True)

    result = node.run({}, {"adapter": "local", "file_path": str(path)}, ctx)

    assert result.status == "success"
    assert result.metrics["point_count"] == 2
    assert result.metrics["z_min"] == pytest.approx(210.0)
    assert result.metrics["z_max"] == pytest.approx(250.0)


def test_local_geoparquet_uses_upstream_aoi_and_refuses_unfiltered_fallback(tmp_path: Path):
    import geopandas as gpd
    import pandas as pd
    from shapely.geometry import Point

    path = tmp_path / "aoi_sites.geoparquet"
    gdf = gpd.GeoDataFrame(
        {"name": ["inside", "outside"], "geometry": [Point(77.1, 28.5), Point(78.0, 29.0)]},
        crs="EPSG:4326",
    ).to_crs("EPSG:32643")
    gdf.to_parquet(path, write_covering_bbox=True, schema_version="1.1.0")
    ctx = ExecutionContext(run_id="aoi", job_id="aoi1", node_id="local", work_dir=str(tmp_path))
    result = DataNode().run(
        {"data": {"bbox": [77.0, 28.0, 77.5, 28.8]}},
        {"adapter": "local", "file_path": str(path)},
        ctx,
    )

    assert result.status == "success", result.error
    assert result.metrics["feature_count"] == 1
    assert result.metrics["aoi_bbox"] == [77.0, 28.0, 77.5, 28.8]
    assert result.metrics["aoi_bbox_source_crs"] != result.metrics["aoi_bbox"]
    assert [feature["properties"]["name"] for feature in result.outputs["data"]["geojson"]["features"]] == ["inside"]

    unindexed = tmp_path / "unindexed.geoparquet"
    gdf.to_parquet(unindexed)
    rejected = DataNode().run(
        {"data": {"bbox": [77.0, 28.0, 77.5, 28.8]}},
        {"adapter": "local", "file_path": str(unindexed)},
        ctx,
    )
    assert rejected.status == "failed"
    assert "refusing to load the full file" in (rejected.error or "")

    table_path = tmp_path / "ordinary.parquet"
    pd.DataFrame({"value": [3]}).to_parquet(table_path)
    tabular = DataNode().run(
        {"data": {"bbox": [77.0, 28.0, 77.5, 28.8]}},
        {"adapter": "local", "file_path": str(table_path)},
        ctx,
    )
    assert tabular.status == "success"
    assert tabular.outputs["data"]["rows"] == [{"value": 3}]


def test_sqlite_and_credential_blocked_reporting(tmp_path: Path):
    ctx = ExecutionContext(run_id="t2", job_id="j2", node_id="n2", work_dir=str(tmp_path))
    node = DataNode()

    # Real SQLite
    db_file = tmp_path / "sensors.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE stations (id INTEGER PRIMARY KEY, name TEXT, val REAL)")
        conn.execute("INSERT INTO stations VALUES (1, 'StationA', 42.5)")
        conn.commit()
    res_sql = node.run({}, {"adapter": "database", "db_provider": "sqlite", "db_path": str(db_file), "sql": "SELECT * FROM stations"}, ctx)
    assert res_sql.status == "success"
    assert len(res_sql.outputs["data"]["rows"]) == 1

    # Credential-gated providers must fail cleanly with explicit secret guidance (never fake data)
    for src, key_name in [
        ("planet", "PLANET_API_KEY"),
        ("maxar", "MAXAR_API_KEY"),
        ("airbus", "AIRBUS_API_KEY"),
        ("iceye", "ICEYE_OAUTH_CREDENTIALS"),
        ("capella_space", "CAPELLA_API_KEY"),
        ("blacksky", "BLACKSKY_API_KEY"),
        ("opentopography", "OPENTOPOGRAPHY_API_KEY"),
        ("nasa_firms", "NASA_FIRMS_MAP_KEY"),
    ]:
        if os.environ.get(key_name):
            continue
        r = node.run({}, {"adapter": "catalog", "source": src, "bbox": "77.1,28.5,77.3,28.7"}, ctx)
        assert r.status == "failed"
        assert key_name in (r.error or "")


def test_live_open_connectors_and_discovery(tmp_path: Path):
    """Execute real live connector tests against open public providers."""
    ctx = ExecutionContext(run_id="live", job_id="live1", node_id="d1", work_dir=str(tmp_path))
    node = DataNode()

    # 1. Global USGS Earthquakes WITHOUT bbox
    r_usgs = node.run({}, {"adapter": "catalog", "source": "usgs_feeds", "collection": "all_day", "limit": 5}, ctx)
    assert r_usgs.status == "success", r_usgs.error
    assert len(r_usgs.outputs["data"]["features"]) >= 1

    # 2. Global NASA EONET WITHOUT bbox
    r_eonet = node.run({}, {"adapter": "catalog", "source": "nasa_eonet", "collection": "all", "limit": 5}, ctx)
    assert r_eonet.status == "success", r_eonet.error

    # 3. geoBoundaries (country ADM0)
    r_gb = node.run({}, {"adapter": "catalog", "source": "geoboundaries", "collection": "ADM0", "iso3": "CHE"}, ctx)
    assert r_gb.status == "success", r_gb.error
    assert r_gb.metrics["feature_count"] >= 1

    # 4. WorldPop REST discovery
    r_wp = node.run({}, {"adapter": "catalog", "source": "worldpop", "collection": "pop", "limit": 3}, ctx)
    assert r_wp.status == "success", r_wp.error
    assert r_wp.metrics["dataset_count"] >= 1

    # 5. Open-Meteo Weather & GloFAS Flood
    r_om = node.run({}, {"adapter": "catalog", "source": "open_meteo", "bbox": "77.1,28.5,77.3,28.7"}, ctx)
    assert r_om.status == "success", r_om.error
    r_glofas = node.run({}, {"adapter": "catalog", "source": "glofas", "bbox": "77.1,28.5,77.3,28.7"}, ctx)
    assert r_glofas.status == "success", r_glofas.error

    # 6. NASA POWER solar & climate timeseries
    r_pwr = node.run({}, {
        "adapter": "catalog",
        "source": "nasa_power",
        "bbox": "77.1,28.5,77.3,28.7",
        "objective": "solar irradiance",
    }, ctx)
    assert r_pwr.status == "success", r_pwr.error
    assert r_pwr.metrics["parameter_count"] >= 1
    assert r_pwr.outputs["data"]["parameter_selection"]["method"] == "live_nasa_power_parameter_metadata"

    # 7. Copernicus Data Space STAC search
    r_cdse = node.run({}, {"adapter": "catalog", "source": "copernicus_dataspace", "collection": "SENTINEL-2", "bbox": "77.1,28.5,77.3,28.7", "limit": 2}, ctx)
    assert r_cdse.status == "success", r_cdse.error

    # 8. NASA Earthdata CMR
    r_cmr = node.run({}, {"adapter": "catalog", "source": "nasa_earthdata", "collection": "HLSL30", "bbox": "77.1,28.5,77.3,28.7", "limit": 2}, ctx)
    assert r_cmr.status == "success", r_cmr.error

    # 9. Overture Maps STAC catalog discovery
    r_ov = node.run({}, {"adapter": "catalog", "source": "overture_maps", "limit": 5}, ctx)
    assert r_ov.status == "success", r_ov.error

    # 10. Natural Earth, Geofabrik, ECMWF, NOAA
    r_ne = node.run({}, {"adapter": "catalog", "source": "natural_earth", "collection": "admin_0_countries", "limit": 3}, ctx)
    assert r_ne.status == "success", r_ne.error
    r_gf = node.run({}, {"adapter": "catalog", "source": "geofabrik", "place_name": "switzerland", "limit": 3}, ctx)
    assert r_gf.status == "success", r_gf.error
    r_ecmwf = node.run({}, {"adapter": "catalog", "source": "ecmwf", "limit": 3}, ctx)
    assert r_ecmwf.status == "success", r_ecmwf.error
    r_noaa = node.run({}, {"adapter": "catalog", "source": "noaa", "limit": 3}, ctx)
    assert r_noaa.status == "success", r_noaa.error

    # 11. Live protocol detection & STAC collection discovery
    eng = UniversalDataEngine()
    det = eng.detect_protocol("https://earth-search.aws.element84.com/v1")
    assert det["protocol"] == "stac"
    cols = eng.discover_collections("aws_earth_search")
    assert "sentinel-2-l2a" in cols["collections"]


def test_nasa_power_uses_live_metadata_for_parameter_selection(monkeypatch, tmp_path: Path):
    calls = []

    def fake_request_json(url, **kwargs):
        calls.append(url)
        if "/api/system/manager/parameters?" in url:
            return {"data": {
                "T2M": {
                    "name": "Air Temperature at 2 Meters",
                    "definition": "Daily average near-surface air temperature.",
                    "units": "C",
                },
                "PRECTOTCORR": {
                    "name": "Corrected Precipitation",
                    "definition": "Daily precipitation amount.",
                    "units": "mm/day",
                },
            }}
        return {"data": {"properties": {"parameter": {"T2M": {"20260101": 11.5}}}}}

    monkeypatch.setattr("core.universal_data_engine.request_json", fake_request_json)
    node = DataNode()
    ctx = ExecutionContext(run_id="power", job_id="power", node_id="data", work_dir=str(tmp_path))
    result = node.run({}, {
        "adapter": "catalog",
        "source": "nasa_power",
        "bbox": "77.1,28.5,77.3,28.7",
        "objective": "air temperature",
        "start": "2024-01-01",
        "end": "2024-01-07",
    }, ctx)

    assert result.status == "success", result.error
    assert list(result.outputs["data"]["parameters"]) == ["T2M"]
    assert result.outputs["data"]["parameter_selection"]["selected"]["T2M"]["units"] == "C"
    assert result.outputs["data"]["retrieval_metadata"]["start_date"] == "20240101"
    assert result.outputs["data"]["retrieval_metadata"]["end_date"] == "20240107"
    assert len(calls) == 2
    assert "/api/system/manager/parameters?" in calls[0]
    assert "parameters=T2M" in calls[1]
    assert "start=20240101" in calls[1]
    assert "end=20240107" in calls[1]


def test_bounded_text_connector_retries_transient_connection_reset(monkeypatch):
    from core.universal_data_engine import _http_get_text

    class Response:
        status = 200
        headers = {"Content-Type": "text/plain"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, _limit):
            return b"provider listing"

    calls = []

    def fake_open(_request, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise urllib.error.URLError("connection reset")
        return Response()

    monkeypatch.setattr("core.universal_data_engine.validate_url", lambda url: url)
    monkeypatch.setattr("core.universal_data_engine.urllib.request.urlopen", fake_open)

    status, content_type, body = _http_get_text("https://provider.example/listing", timeout=4, max_bytes=1024)

    assert status == 200
    assert content_type == "text/plain"
    assert body == "provider listing"
    assert calls == [4, 4]


def test_autonomous_tools_and_server_endpoints():
    tools = AgentToolRegistry(project_id="001")
    cap_res = tools.execute("discover_data_capabilities", {"intent": "vegetation ndvi satellite"})
    assert cap_res["ok"] is True and len(cap_res["recommended"]) >= 1

    from backend.server import app
    client = TestClient(app)
    r1 = client.get("/api/data/discover", params={"intent": "earthquake seismic"})
    assert r1.status_code == 200
    assert r1.json()["recommended_sources"][0]["source"] == "usgs_feeds"

    r2 = client.post("/api/data/select-bands", json={"available_assets": {"B04": {}, "B08": {}, "B03": {}}, "objective": "ndvi vegetation"})
    assert r2.status_code == 200
    assert r2.json()["selected_mapping"]["nir"] == "B08"
