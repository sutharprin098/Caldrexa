# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Generic capability-driven data source registry and configuration validator.

Every data adapter, catalog provider, database backend, cloud object store, and
geospatial protocol declares explicit capability metadata (spatial scope,
required parameters, optional parameters, collection contracts, credentials,
and output types). Configuration validation inspects verified capabilities
and already-available inputs/context rather than applying hardcoded bbox rules
or domain-specific patches.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

BBOX_RE = re.compile(
    r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$"
)


_GLOBAL_SENTINEL_BBOX_TOKENS = {
    "global", "globally", "world", "worldwide", "earth", "planet",
    "all", "none", "null", "auto", "n/a", "na", "any",
}


def is_global_extent_bbox(bbox: Optional[List[float]]) -> bool:
    """Return True when a numeric bbox covers essentially the entire globe."""
    return bool(
        bbox
        and len(bbox) == 4
        and bbox[0] <= -175.0
        and bbox[2] >= 175.0
        and bbox[1] <= -80.0
        and bbox[3] >= 80.0
    )


def parse_and_validate_bbox(raw: Any) -> Optional[List[float]]:
    """Parse a 4-tuple or comma-separated WGS84 bbox and verify bounds."""
    if raw is None:
        return None
    vals: List[float]
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        try:
            vals = [float(x) for x in raw]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid bounding box coordinates: {raw}") from exc
    else:
        txt = str(raw).strip()
        if not txt or txt.lower() in _GLOBAL_SENTINEL_BBOX_TOKENS:
            return None
        m = BBOX_RE.match(txt)
        if not m:
            raise ValueError(
                f"Invalid bounding box '{txt}': expected 'west,south,east,north' numeric coordinates."
            )
        vals = [float(m.group(i)) for i in range(1, 5)]

    west, south, east, north = vals
    if not (-180.0 <= west <= 180.0 and -180.0 <= east <= 180.0 and -90.0 <= south <= 90.0 and -90.0 <= north <= 90.0):
        raise ValueError(
            f"Bounding box {vals} is out of WGS84 range [-180..180, -90..90]."
        )
    if west >= east or south >= north:
        raise ValueError(
            f"Invalid bounding box {vals}: expected west < east and south < north."
        )
    return [west, south, east, north]


# Verified runtime capability contracts for all built-in catalog providers.
# `spatial_mode` semantics:
#   - "bbox_required": Regional tile/point/overpass API; requires a valid AOI bbox (from config, upstream input, or AOI file).
#   - "global_or_bbox": Feed/catalog natively supports global queries with NO bbox, and optionally filters by bbox when supplied.
#   - "place_or_bbox": Geometry/place resolver accepting either `place_name` or `bbox`.
#   - "none": Non-spatial or self-describing source; never requires bbox.
CATALOG_SOURCE_CAPABILITIES: Dict[str, Dict[str, Any]] = {
    # ------------------------------------------------------------
    # SATELLITE & EARTH OBSERVATION PROVIDERS (8)
    # ------------------------------------------------------------
    "planetary_computer": {
        "source": "planetary_computer",
        "title": "Microsoft Planetary Computer STAC",
        "category": "satellite_raster",
        "protocol": "stac",
        "spatial_mode": "bbox_required",
        "requires_collection": True,
        "supports_cog_window": True,
        "collections": [
            "sentinel-2-l2a",
            "landsat-c2-l2",
            "sentinel-1-rtc",
            "cop-dem-glo-30",
            "cop-dem-glo-90",
            "nasadem",
            "esa-worldcover",
        ],
        "required_params": ["source", "collection", "bbox"],
        "optional_params": ["download_assets", "asset_key", "asset_keys", "required_asset_keys", "clip_to_bbox", "limit", "max_downloads", "datetime"],
        "output_kind": "raster_and_geojson",
        "tags": ["satellite", "optical", "sar", "dem", "stac", "cog", "ndvi", "ndwi", "landcover"],
        "description": "Cloud-Optimized GeoTIFF satellite imagery, SAR, land cover, and global DEMs via STAC.",
    },
    "aws_earth_search": {
        "source": "aws_earth_search",
        "title": "Element84 AWS Earth Search STAC",
        "category": "satellite_raster",
        "protocol": "stac",
        "spatial_mode": "bbox_required",
        "requires_collection": True,
        "supports_cog_window": True,
        "collections": [
            "sentinel-2-l2a",
            "sentinel-2-l1c",
            "sentinel-1-grd",
            "landsat-c2-l2",
            "cop-dem-glo-30",
        ],
        "required_params": ["source", "collection", "bbox"],
        "optional_params": ["download_assets", "asset_key", "asset_keys", "required_asset_keys", "clip_to_bbox", "limit", "max_downloads", "datetime"],
        "output_kind": "raster_and_geojson",
        "tags": ["satellite", "optical", "sar", "dem", "stac", "cog", "aws"],
        "description": "Open STAC catalog for Sentinel-2, Sentinel-1, Landsat, and Copernicus DEM on AWS.",
    },
    "copernicus_dataspace": {
        "source": "copernicus_dataspace",
        "title": "Copernicus Data Space Ecosystem (CDSE)",
        "category": "satellite_raster",
        "protocol": "stac",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "sentinel-2-l2a",
        "collections": ["sentinel-2-l2a", "sentinel-2-l1c", "sentinel-1-grd", "sentinel-3-olci-2-lfr-ntc", "sentinel-5p-l2-no2-offl"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime", "download_assets"],
        "optional_credentials": ["COPERNICUS_ACCESS_TOKEN", "COPERNICUS_CLIENT_ID", "COPERNICUS_CLIENT_SECRET"],
        "output_kind": "raster_and_geojson",
        "tags": ["satellite", "sentinel", "copernicus", "stac", "optical", "sar", "atmosphere"],
        "description": "European Copernicus Sentinel-1/2/3/5P and DEM catalog via CDSE STAC.",
    },
    "nasa_earthdata": {
        "source": "nasa_earthdata",
        "title": "NASA Earthdata CMR",
        "category": "satellite_raster",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "HLSL30",
        "collections": ["HLSL30", "HLSS30", "MOD13Q1", "MYD11A1", "GPM_3IMERGDF", "SMAP_L3"],
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "limit", "datetime", "keyword"],
        "optional_credentials": ["NASA_EARTHDATA_TOKEN"],
        "output_kind": "geojson",
        "tags": ["satellite", "nasa", "hls", "modis", "precipitation", "soil_moisture", "lst", "cmr"],
        "description": "NASA Common Metadata Repository (CMR) for MODIS, HLS, VIIRS, GPM, and SMAP granules.",
    },
    "gee": {
        "source": "gee",
        "title": "Google Earth Engine",
        "category": "satellite_raster",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": True,
        "collections": ["COPERNICUS/S2_SR_HARMONIZED", "COPERNICUS/S1_GRD", "USGS/SRTMGL1_003", "LANDSAT/LC08/C02/T1_L2"],
        "required_params": ["source", "collection", "bbox"],
        "optional_params": ["limit", "datetime", "asset_keys"],
        "requires_credentials": ["GEE_SERVICE_ACCOUNT"],
        "output_kind": "raster_and_geojson",
        "tags": ["satellite", "gee", "earth_engine", "optical", "sar", "dem"],
        "description": "Authenticated Google Earth Engine collection access.",
    },
    "opentopography": {
        "source": "opentopography",
        "title": "OpenTopography Global DEM & Terrain",
        "category": "satellite_raster",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "COP30",
        "collections": ["SRTMGL3", "SRTMGL1", "AW3D30", "COP30", "COP90", "NASADEM"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "output_format"],
        "requires_credentials": ["OPENTOPOGRAPHY_API_KEY"],
        "output_kind": "raster_and_geojson",
        "tags": ["dem", "elevation", "terrain", "slope", "lidar", "srtm", "cop30", "topography"],
        "description": "Global high-resolution DEM GeoTIFF extraction (SRTM, ALOS, Copernicus DEM, NASADEM).",
    },
    "sentinel_hub": {
        "source": "sentinel_hub",
        "title": "Sentinel Hub Catalog & Process API",
        "category": "satellite_raster",
        "protocol": "stac",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "sentinel-2-l2a",
        "collections": ["sentinel-2-l2a", "sentinel-1-grd", "landsat-ot-l2", "dem"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime"],
        "requires_credentials": ["SENTINEL_HUB_CLIENT_ID", "SENTINEL_HUB_CLIENT_SECRET"],
        "output_kind": "raster_and_geojson",
        "tags": ["satellite", "sentinel", "stac", "process_api", "optical", "sar"],
        "description": "Authenticated Sentinel Hub OAuth2 STAC Catalog & raster processing.",
    },
    "usgs_earthexplorer": {
        "source": "usgs_earthexplorer",
        "title": "USGS EarthExplorer / M2M",
        "category": "satellite_raster",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "landsat_ot_c2_l2",
        "collections": ["landsat_ot_c2_l2", "landsat_etm_c2_l2", "srtm_v3"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime"],
        "requires_credentials": ["USGS_M2M_USERNAME", "USGS_M2M_TOKEN"],
        "output_kind": "geojson",
        "tags": ["satellite", "landsat", "usgs", "earthexplorer", "m2m"],
        "description": "Authenticated USGS Machine-to-Machine (M2M) Landsat & archive scene search.",
    },
    "esri_world_imagery": {
        "source": "esri_world_imagery",
        "title": "Esri World Imagery High-Res Orthomosaic",
        "category": "satellite_raster",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "world_imagery_z17",
        "collections": ["world_imagery_z17", "world_imagery_z18"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "download_assets"],
        "output_kind": "raster_and_geojson",
        "tags": ["satellite", "aerial", "rgb", "orthomosaic", "basemap"],
        "description": "Georeferenced high-resolution RGB aerial/satellite GeoTIFF mosaic for an AOI.",
    },

    # ------------------------------------------------------------
    # GIS & VECTOR PROVIDERS (8)
    # ------------------------------------------------------------
    "openstreetmap": {
        "source": "openstreetmap",
        "title": "OpenStreetMap / Nominatim / Overpass",
        "category": "vector_gis",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "amenity",
        "collections": [
            "amenity",
            "natural=water",
            "waterway=river",
            "landuse=forest",
            "highway",
            "building",
            "boundary",
            "park",
        ],
        "collection_overrides": {
            "boundary": {
                "spatial_mode": "place_or_bbox",
                "required_params": ["source"],
                "description": "Administrative polygon boundary resolved by place_name or bbox.",
            },
            "boundaries": {"spatial_mode": "place_or_bbox", "required_params": ["source"]},
            "admin": {"spatial_mode": "place_or_bbox", "required_params": ["source"]},
            "border": {"spatial_mode": "place_or_bbox", "required_params": ["source"]},
        },
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "place_name", "limit"],
        "output_kind": "geojson",
        "tags": ["vector", "osm", "roads", "buildings", "water", "poi", "boundary"],
        "description": "Vector infrastructure, water, roads, buildings, and administrative boundaries.",
    },
    "overture_maps": {
        "source": "overture_maps",
        "title": "Overture Maps Foundation Catalog",
        "category": "vector_gis",
        "protocol": "stac",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "buildings",
        "collections": ["buildings", "places", "transportation", "divisions", "base", "addresses"],
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "limit"],
        "output_kind": "geojson",
        "tags": ["vector", "overture", "buildings", "places", "roads", "divisions", "geoparquet"],
        "description": "Overture Maps open global themes & GeoParquet STAC release discovery.",
    },
    "geoboundaries": {
        "source": "geoboundaries",
        "title": "geoBoundaries Administrative Polygons",
        "category": "vector_gis",
        "protocol": "rest",
        "spatial_mode": "none",
        "requires_collection": False,
        "default_collection": "ADM1",
        "collections": ["ADM0", "ADM1", "ADM2"],
        "required_params": ["source"],
        "optional_params": ["collection", "iso3", "place_name", "limit"],
        "output_kind": "geojson",
        "tags": ["vector", "admin", "boundary", "country", "state", "district", "polygon"],
        "description": "Open global political & administrative boundaries (ADM0/ADM1/ADM2 GeoJSON).",
    },
    "natural_earth": {
        "source": "natural_earth",
        "title": "Natural Earth Vector Datasets",
        "category": "vector_gis",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "admin_0_countries",
        "collections": [
            "admin_0_countries",
            "populated_places",
            "coastline",
            "rivers_lake_centerlines",
            "lakes",
        ],
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "limit"],
        "output_kind": "geojson",
        "tags": ["vector", "countries", "coastline", "rivers", "lakes", "cities", "global"],
        "description": "Natural Earth 1:110m/1:50m global cultural & physical vector GeoJSON layers.",
    },
    "hydrosheds": {
        "source": "hydrosheds",
        "title": "HydroSHEDS Basins & River Networks",
        "category": "vector_gis",
        "protocol": "arcgis_rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "HydroBASINS_lev06",
        "collections": ["HydroBASINS_lev06", "HydroRIVERS", "HydroLAKES", "HydroATLAS"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit"],
        "output_kind": "geojson",
        "tags": ["hydrology", "watershed", "basin", "river", "drainage", "vector"],
        "description": "HydroSHEDS global hydrological basins, river networks, and lake polygons.",
    },
    "worldpop": {
        "source": "worldpop",
        "title": "WorldPop Global Population API",
        "category": "vector_gis",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "pop",
        "collections": ["pop", "agesex", "urban_change"],
        "required_params": ["source"],
        "optional_params": ["collection", "iso3", "year", "limit"],
        "output_kind": "geojson",
        "tags": ["population", "demographics", "census", "raster_catalog", "worldpop"],
        "description": "WorldPop REST API for high-resolution population datasets and GeoTIFF links.",
    },
    "geofabrik": {
        "source": "geofabrik",
        "title": "Geofabrik OSM Regional Extracts",
        "category": "vector_gis",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "all",
        "collections": ["all", "europe", "asia", "north-america", "south-america", "africa", "australia-oceania"],
        "required_params": ["source"],
        "optional_params": ["collection", "place_name", "bbox", "limit"],
        "output_kind": "geojson",
        "tags": ["osm", "extract", "pbf", "shapefile", "regional", "geofabrik"],
        "description": "Live Geofabrik index-v1 GeoJSON regional extract extents and PBF/SHP download links.",
    },
    "wikipedia_geo": {
        "source": "wikipedia_geo",
        "title": "Georeferenced Landmarks & Context (MediaWiki GeoSearch)",
        "category": "vector_gis",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "radius_10km",
        "collections": ["radius_5km", "radius_10km", "radius_25km"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit"],
        "output_kind": "geojson",
        "tags": ["poi", "landmarks", "vector", "context"],
        "description": "Georeferenced landmarks and spatial POIs around the AOI.",
    },

    # ------------------------------------------------------------
    # CLIMATE, HAZARD & MONITORING PROVIDERS (11)
    # ------------------------------------------------------------
    "usgs_feeds": {
        "source": "usgs_feeds",
        "title": "USGS Seismic & Earthquake Feeds",
        "category": "earth_observation_events",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "all_day",
        "collections": [
            "all_hour",
            "all_day",
            "m1.0_day",
            "m2.5_day",
            "m4.5_day",
            "significant_day",
            "all_week",
            "m2.5_week",
            "m4.5_week",
            "all_month",
            "bbox_query",
        ],
        "collection_overrides": {
            "bbox_query": {
                "spatial_mode": "bbox_required",
                "required_params": ["source", "bbox"],
                "description": "Regional FDSN seismic event search within a specific bounding box.",
            }
        },
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "limit", "min_magnitude"],
        "output_kind": "geojson",
        "tags": ["earthquake", "seismic", "usgs", "hazard", "global", "realtime"],
        "description": "Live global GeoJSON feeds (no bbox required) and optional regional FDSN bbox queries.",
    },
    "nasa_eonet": {
        "source": "nasa_eonet",
        "title": "NASA EONET Natural Events",
        "category": "earth_observation_events",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "all",
        "collections": ["all", "wildfires", "floods", "severeStorms", "volcanoes", "landslides", "drought"],
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "limit"],
        "output_kind": "geojson",
        "tags": ["hazard", "wildfire", "flood", "storm", "volcano", "eonet", "global"],
        "description": "Global active natural hazard events from NASA EONET v3 with optional spatial bbox filtering.",
    },
    "nasa_firms": {
        "source": "nasa_firms",
        "title": "NASA FIRMS Active Fire & Thermal Anomalies",
        "category": "climate_monitoring",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "VIIRS_SNPP_NRT",
        "collections": ["VIIRS_SNPP_NRT", "VIIRS_NOAA20_NRT", "MODIS_NRT"],
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "days", "limit"],
        "requires_credentials": ["NASA_FIRMS_MAP_KEY"],
        "output_kind": "geojson",
        "tags": ["fire", "wildfire", "thermal", "viirs", "modis", "firms", "hazard"],
        "description": "Near real-time active fire hotspots from MODIS and VIIRS via NASA FIRMS API.",
    },
    "open_meteo": {
        "source": "open_meteo",
        "title": "Open-Meteo Weather Forecast",
        "category": "meteorology",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "forecast",
        "collections": ["forecast", "temperature_rain", "wind_gusts", "humidity_pressure", "soil_moisture", "solar_radiation", "hourly_all"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection"],
        "output_kind": "geojson_and_timeseries",
        "tags": ["weather", "forecast", "temperature", "precipitation", "wind", "climate"],
        "description": "Live meteorological telemetry & forecasts for an AOI centroid/bbox.",
    },
    "open_meteo_aqi": {
        "source": "open_meteo_aqi",
        "title": "Open-Meteo Air Quality Index",
        "category": "air_quality",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "us_aqi",
        "collections": ["us_aqi", "pm2_5", "pm10", "air_quality"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection"],
        "output_kind": "geojson_and_timeseries",
        "tags": ["air_quality", "aqi", "pm2.5", "pm10", "pollution"],
        "description": "Live PM2.5, PM10, and US AQI atmospheric measurements.",
    },
    "open_meteo_air_quality": {
        "source": "open_meteo_air_quality",
        "title": "Open-Meteo Extended Atmospheric Chemistry",
        "category": "air_quality",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "pm2_5_aqi",
        "collections": ["pm2_5_aqi", "pm10_co_no2", "ozone_so2", "dust_uv_index", "european_aqi"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection"],
        "output_kind": "geojson_and_timeseries",
        "tags": ["air_quality", "no2", "ozone", "so2", "dust", "uv"],
        "description": "Extended atmospheric pollutants (CO, NO2, O3, SO2, dust, UV, European AQI).",
    },
    "glofas": {
        "source": "glofas",
        "title": "GloFAS Global Flood & River Discharge",
        "category": "hydrology",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "river_discharge",
        "collections": ["river_discharge", "river_discharge_mean", "river_discharge_max"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection"],
        "output_kind": "geojson_and_timeseries",
        "tags": ["flood", "river", "discharge", "hydrology", "glofas"],
        "description": "Copernicus GloFAS hydrological river discharge & flood ensemble telemetry.",
    },
    "open_meteo_flood": {
        "source": "open_meteo_flood",
        "title": "Open-Meteo GloFAS River Discharge",
        "category": "hydrology",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "river_discharge",
        "collections": ["river_discharge", "river_discharge_mean", "river_discharge_max"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection"],
        "output_kind": "geojson_and_timeseries",
        "tags": ["flood", "river", "discharge", "hydrology", "glofas"],
        "description": "Hydrological river discharge & flood ensemble telemetry (GloFAS alias).",
    },
    "ecmwf": {
        "source": "ecmwf",
        "title": "ECMWF Open Data & CDS",
        "category": "climate_monitoring",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "ifs_open_data",
        "collections": ["ifs_open_data", "aifs_open_data", "era5_reanalysis"],
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "datetime", "limit"],
        "optional_credentials": ["CDSAPI_KEY"],
        "output_kind": "geojson",
        "tags": ["climate", "ecmwf", "era5", "forecast", "grib", "reanalysis"],
        "description": "ECMWF open forecast index & Copernicus Climate Data Store (CDS) access.",
    },
    "noaa": {
        "source": "noaa",
        "title": "NOAA Weather & Climate Monitoring",
        "category": "climate_monitoring",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "active_alerts",
        "collections": ["active_alerts", "point_forecast", "ncei_datasets"],
        "collection_overrides": {
            "point_forecast": {
                "spatial_mode": "bbox_required",
                "required_params": ["source", "bbox"],
            }
        },
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "limit"],
        "optional_credentials": ["NOAA_CDO_TOKEN"],
        "output_kind": "geojson",
        "tags": ["noaa", "weather", "alerts", "climate", "storms"],
        "description": "NOAA Weather Service active GeoJSON alerts, point forecasts, and NCEI climate datasets.",
    },
    "openaq": {
        "source": "openaq",
        "title": "OpenAQ Global Air Quality Network",
        "category": "air_quality",
        "protocol": "rest",
        "spatial_mode": "global_or_bbox",
        "requires_collection": False,
        "default_collection": "locations",
        "collections": ["locations", "sensors", "countries"],
        "required_params": ["source"],
        "optional_params": ["collection", "bbox", "limit"],
        "requires_credentials": ["OPENAQ_API_KEY"],
        "output_kind": "geojson",
        "tags": ["air_quality", "openaq", "pm2.5", "sensors", "monitoring"],
        "description": "OpenAQ v3 global ground air-quality monitoring stations.",
    },
    "nasa_power": {
        "source": "nasa_power",
        "title": "NASA POWER Solar & Agroclimatology",
        "category": "climate_monitoring",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "RE",
        "collections": ["RE", "AG", "SB"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "parameters", "start", "end"],
        "output_kind": "geojson_and_timeseries",
        "tags": ["solar", "radiation", "agroclimatology", "climate", "nasa_power", "temperature"],
        "description": "NASA POWER daily solar irradiance, temperature, wind, and precipitation timeseries.",
    },

    # ------------------------------------------------------------
    # COMMERCIAL SATELLITE PROVIDERS (6 — authorized credentials)
    # ------------------------------------------------------------
    "planet": {
        "source": "planet",
        "title": "Planet Labs Data API",
        "category": "commercial_satellite",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "PSScene",
        "collections": ["PSScene", "SkySatCollect", "REOrthoTile"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime"],
        "requires_credentials": ["PLANET_API_KEY"],
        "output_kind": "geojson",
        "tags": ["commercial", "planet", "planetscope", "skysat", "high_res"],
        "description": "Commercial PlanetScope / SkySat imagery search via authorized PLANET_API_KEY.",
    },
    "maxar": {
        "source": "maxar",
        "title": "Maxar Discovery STAC API",
        "category": "commercial_satellite",
        "protocol": "stac",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "wv03-vnir",
        "collections": ["wv03-vnir", "wv02-vnir", "ge01", "legion"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime"],
        "requires_credentials": ["MAXAR_API_KEY"],
        "output_kind": "geojson",
        "tags": ["commercial", "maxar", "worldview", "very_high_res", "stac"],
        "description": "Commercial Maxar WorldView/GeoEye/Legion STAC discovery via MAXAR_API_KEY.",
    },
    "airbus": {
        "source": "airbus",
        "title": "Airbus OneAtlas Living Library",
        "category": "commercial_satellite",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "pneo",
        "collections": ["pneo", "phr", "spot"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime"],
        "requires_credentials": ["AIRBUS_API_KEY"],
        "output_kind": "geojson",
        "tags": ["commercial", "airbus", "pleiades", "spot", "oneatlas"],
        "description": "Commercial Airbus Pleiades Neo & SPOT search via AIRBUS_API_KEY.",
    },
    "iceye": {
        "source": "iceye",
        "title": "ICEYE Commercial SAR Catalog",
        "category": "commercial_satellite",
        "protocol": "stac",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "sar-spot",
        "collections": ["sar-spot", "sar-strip", "sar-scan"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime"],
        "requires_credentials": ["ICEYE_OAUTH_CREDENTIALS"],
        "output_kind": "geojson",
        "tags": ["commercial", "iceye", "sar", "radar", "x_band"],
        "description": "Commercial ICEYE SAR catalog via encrypted OAuth credentials JSON containing client_id, client_secret, and token_url.",
    },
    "capella_space": {
        "source": "capella_space",
        "title": "Capella Space SAR STAC",
        "category": "commercial_satellite",
        "protocol": "stac",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "capella-geo",
        "collections": ["capella-geo", "capella-slc", "capella-gec"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime"],
        "requires_credentials": ["CAPELLA_API_KEY"],
        "output_kind": "geojson",
        "tags": ["commercial", "capella", "sar", "radar", "stac"],
        "description": "Commercial Capella Space SAR STAC search via authorized CAPELLA_API_KEY.",
    },
    "blacksky": {
        "source": "blacksky",
        "title": "BlackSky Spectra Catalog",
        "category": "commercial_satellite",
        "protocol": "rest",
        "spatial_mode": "bbox_required",
        "requires_collection": False,
        "default_collection": "imagery",
        "collections": ["imagery", "burst"],
        "required_params": ["source", "bbox"],
        "optional_params": ["collection", "limit", "datetime"],
        "requires_credentials": ["BLACKSKY_API_KEY"],
        "output_kind": "geojson",
        "tags": ["commercial", "blacksky", "high_revisit", "optical"],
        "description": "Commercial BlackSky Spectra imagery catalog via authorized BLACKSKY_API_KEY.",
    },

    # ------------------------------------------------------------
    # LOCAL FILES ADAPTER CAPABILITY CONTRACT
    # ------------------------------------------------------------
    "local_files": {
        "source": "local_files",
        "title": "Local Raster, Vector, Scientific & Point Cloud Files",
        "category": "local_file",
        "protocol": "file",
        "spatial_mode": "none",
        "requires_collection": False,
        "collections": [
            "auto", "raster", "vector", "table", "scientific", "pointcloud",
            "geotiff_cog", "geojson", "shapefile_shp", "geopackage", "kmz_kml",
            "csv_json", "netcdf", "hdf5", "geoparquet", "las_laz",
        ],
        "required_params": ["file_path"],
        "optional_params": ["data_type", "band", "variable", "colormap", "lat_col", "lon_col"],
        "output_kind": "auto_detected",
        "tags": ["local", "geotiff", "cog", "shp", "geojson", "gpkg", "kml", "csv", "netcdf", "hdf5", "geoparquet", "las", "laz"],
        "description": "Local GeoTIFF, COG, SHP, GeoJSON, GPKG, KML, CSV, NetCDF, HDF5, GeoParquet, LAS, LAZ, or directory.",
    },
}

DATABASE_BACKENDS: List[str] = ["sqlite", "postgresql", "postgis", "mysql", "mongodb", "supabase"]
CLOUD_STORAGE_BACKENDS: List[str] = ["aws_s3", "azure_blob", "gcs", "minio"]
SUPPORTED_PROTOCOLS: List[str] = [
    "rest", "stac", "wms", "wfs", "wcs", "wmts", "ogc_api", "arcgis_rest", "websocket", "custom_api", "private_server"
]
SUPPORTED_LOCAL_FORMATS: List[str] = [
    ".tif", ".tiff", ".img", ".jp2", ".vrt", ".asc",
    ".shp", ".zip", ".geojson", ".json", ".gpkg", ".kml", ".kmz",
    ".csv", ".tsv", ".xlsx", ".xls",
    ".nc", ".nc4", ".h5", ".hdf5", ".he5",
    ".parquet", ".geoparquet", ".las", ".laz",
]


def get_supported_data_sources_map() -> Dict[str, List[str]]:
    """Return {source: [collections]} derived dynamically from registered capabilities."""
    reg = DataSourceRegistry()
    out: Dict[str, List[str]] = {}
    for item in reg.discover_catalog_sources():
        src = str(item.get("source") or "").strip()
        if src:
            out[src] = list(item.get("collections") or [])
    return out


class DataSourceRegistry:
    """Central runtime capability discovery & generic configuration validator for the universal Data node."""

    def discover_catalog_sources(self) -> List[Dict[str, Any]]:
        sources: Dict[str, Dict[str, Any]] = {
            k: dict(v) for k, v in CATALOG_SOURCE_CAPABILITIES.items()
        }
        raw = os.getenv("CALDREXA_DATA_SOURCES", "").strip()
        if raw:
            try:
                decoded = json.loads(raw)
                if isinstance(decoded, list):
                    for item in decoded:
                        if isinstance(item, dict):
                            key = str(item.get("source") or item.get("source_type") or "").strip()
                            if key:
                                entry = {
                                    "source": key,
                                    "title": item.get("title") or key,
                                    "category": item.get("category") or "custom",
                                    "protocol": item.get("protocol") or "rest",
                                    "spatial_mode": item.get("spatial_mode") or "none",
                                    "requires_collection": bool(item.get("requires_collection", False)),
                                    "collections": list(item.get("collections") or []),
                                    "required_params": list(item.get("required_params") or ["source"]),
                                    "optional_params": list(item.get("optional_params") or []),
                                    "description": item.get("description") or "Runtime-configured data source.",
                                }
                                sources[key] = entry
            except json.JSONDecodeError:
                pass
        return list(sources.values())

    def discover(self) -> List[Dict[str, Any]]:
        """Discover all catalog providers, local formats, databases, cloud buckets, and protocols."""
        items: List[Dict[str, Any]] = []
        for src in self.discover_catalog_sources():
            items.append({
                "source_type": src["source"],
                "adapter": "local" if src["source"] == "local_files" else "catalog",
                "node_type": "data",
                **src,
            })
        items.extend([
            {
                "source_type": "api",
                "adapter": "api",
                "node_type": "data",
                "category": "protocol",
                "protocols": SUPPORTED_PROTOCOLS,
                "title": "REST / STAC / OGC (WMS, WFS, WCS, WMTS, OGC API) / ArcGIS / WebSocket",
                "spatial_mode": "none",
                "required_params": ["url"],
                "optional_params": ["protocol", "method", "layer", "collection", "bbox", "headers_json", "query_params_json", "body_json", "secret_name", "secret_auth", "response_path", "ws_max_messages"],
                "description": "Connect to any REST, STAC, WMS, WFS, WCS, WMTS, OGC API, ArcGIS REST, WebSocket, custom API, or private server.",
            },
            {
                "source_type": "database",
                "adapter": "database",
                "node_type": "data",
                "category": "database",
                "backends": DATABASE_BACKENDS,
                "title": "Databases (PostgreSQL / PostGIS / MySQL / SQLite / MongoDB / Supabase)",
                "spatial_mode": "none",
                "required_params": ["db_provider"],
                "optional_params": ["sql", "db_path", "connection_url_secret", "mongo_collection", "mongo_filter_json", "supabase_project_ref"],
                "description": "Query SQLite, PostgreSQL, PostGIS, MySQL, MongoDB, or Supabase using encrypted vault credentials.",
            },
            {
                "source_type": "cloud_storage",
                "adapter": "cloud_storage",
                "node_type": "data",
                "category": "cloud_storage",
                "backends": CLOUD_STORAGE_BACKENDS,
                "title": "Cloud Object Storage (AWS S3 / Azure Blob / GCS / MinIO)",
                "spatial_mode": "none",
                "required_params": ["storage_provider", "bucket"],
                "optional_params": ["object_key", "prefix", "endpoint_url", "secret_name", "operation"],
                "description": "Read or list geospatial & tabular objects from AWS S3, Azure Blob, Google Cloud Storage, or MinIO.",
            },
        ])
        return items

    def infer_adapter(self, config: Dict[str, Any]) -> str:
        """Determine the active universal Data adapter from explicit config fields."""
        explicit = str(config.get("adapter") or "").strip().lower()
        if explicit in {"catalog", "local", "api", "database", "cloud_storage"}:
            if explicit == "catalog" and str(config.get("source") or "").strip() == "local_files":
                return "local"
            return explicit
        src = str(config.get("source") or "").strip()
        if src == "local_files":
            return "local"
        if config.get("storage_provider") or config.get("bucket"):
            return "cloud_storage"
        if (
            config.get("sql")
            or config.get("db_provider")
            or config.get("supabase_project_ref")
            or config.get("db_path")
            or config.get("mongo_collection")
        ):
            return "database"
        if (config.get("url") or config.get("protocol")) and not src:
            return "api"
        if config.get("file_path") and not src:
            return "local"
        return "catalog"

    def get_capability(self, source: str, collection: str = "") -> Optional[Dict[str, Any]]:
        sources = {s["source"]: s for s in self.discover_catalog_sources()}
        base = sources.get(str(source or "").strip())
        if not base:
            return None
        cap = dict(base)
        col = str(collection or "").strip()
        overrides = cap.get("collection_overrides") or {}
        if col and col in overrides:
            cap.update(overrides[col])
        elif col and col.lower() in overrides:
            cap.update(overrides[col.lower()])
        return cap

    def credential_status(self, source: str) -> Dict[str, Any]:
        """Check whether a source's required/optional credentials exist in vault or env."""
        from core.secrets_vault import get_secret
        cap = self.get_capability(source) or {}
        req = list(cap.get("requires_credentials") or [])
        opt = list(cap.get("optional_credentials") or [])
        missing_req = [k for k in req if not (get_secret(k) or os.environ.get(k) or "").strip()]
        present_opt = [k for k in opt if (get_secret(k) or os.environ.get(k) or "").strip()]
        return {
            "source": source,
            "ready": len(missing_req) == 0,
            "required_credentials": req,
            "missing_credentials": missing_req,
            "optional_credentials": opt,
            "present_optional": present_opt,
        }

    def select_sources_for_intent(self, intent: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Scientifically rank registered providers for a user's objective without hardcoding workflows."""
        tokens = set(re.findall(r"[a-z0-9_]{2,}", (intent or "").lower()))
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for cap in self.discover_catalog_sources():
            if cap["source"] == "local_files":
                continue
            text = " ".join([
                cap.get("source", ""),
                cap.get("title", ""),
                cap.get("category", ""),
                cap.get("description", ""),
                " ".join(cap.get("tags") or []),
                " ".join(cap.get("collections") or []),
            ]).lower()
            cap_tokens = set(re.findall(r"[a-z0-9_]{2,}", text))
            overlap = len(tokens & cap_tokens)
            cred = self.credential_status(cap["source"])
            # Prefer ready open connectors slightly when scores tie, while keeping commercial ones discoverable.
            score = float(overlap) + (0.25 if cred["ready"] else -0.1)
            if overlap > 0 or not tokens:
                scored.append((score, {**cap, "credentials_ready": cred["ready"], "missing_credentials": cred["missing_credentials"]}))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [row for _, row in scored[:max(1, top_k)]]

    @staticmethod
    def resolve_available_bbox(inputs: Optional[Dict[str, Any]], config: Dict[str, Any]) -> Tuple[Optional[List[float]], Optional[str]]:
        """Extract and validate a bbox from upstream inputs, AOI file, or config without requiring one prematurely."""
        inputs = inputs or {}
        for port_key in ("event", "data", "input", "result"):
            ev = inputs.get(port_key)
            if isinstance(ev, dict) and isinstance(ev.get("bbox"), (list, tuple)) and len(ev["bbox"]) == 4:
                try:
                    return parse_and_validate_bbox(ev["bbox"]), None
                except ValueError as exc:
                    return None, str(exc)

        raw_bbox = config.get("bbox")
        if raw_bbox is not None and str(raw_bbox).strip() != "":
            try:
                return parse_and_validate_bbox(raw_bbox), None
            except ValueError as exc:
                return None, str(exc)

        fp = str(config.get("file_path") or "").strip().strip('"')
        if fp and os.path.isfile(fp) and fp.lower().endswith((".geojson", ".json")):
            try:
                with open(fp, "r", encoding="utf-8") as fh:
                    fc = json.load(fh)
                lons: List[float] = []
                lats: List[float] = []

                def _walk(coords: Any) -> None:
                    if isinstance(coords, (list, tuple)) and coords:
                        if isinstance(coords[0], (int, float)) and len(coords) >= 2:
                            lons.append(float(coords[0]))
                            lats.append(float(coords[1]))
                        else:
                            for c in coords:
                                _walk(c)

                for feat in (fc.get("features") or []) if isinstance(fc, dict) else []:
                    if isinstance(feat, dict):
                        _walk((feat.get("geometry") or {}).get("coordinates"))
                if lons and lats:
                    minx, miny, maxx, maxy = min(lons), min(lats), max(lons), max(lats)
                    if minx == maxx:
                        minx, maxx = max(-180.0, minx - 0.01), min(180.0, maxx + 0.01)
                    if miny == maxy:
                        miny, maxy = max(-90.0, miny - 0.01), min(90.0, maxy + 0.01)
                    return [minx, miny, maxx, maxy], None
            except Exception:
                pass

        return None, None

    def validate_config(
        self,
        config: Dict[str, Any],
        inputs: Optional[Dict[str, Any]] = None,
        strict_runtime: bool = False,
    ) -> Dict[str, Any]:
        """Generic capability-driven validation for the universal Data node."""
        cfg = dict(config or {})
        adapter = self.infer_adapter(cfg)
        errors: List[str] = []
        missing_params: List[str] = []

        if adapter == "local":
            fp = str(cfg.get("file_path") or "").strip().strip('"')
            upstream_fp = ""
            if isinstance((inputs or {}).get("data"), dict):
                upstream_fp = str(inputs["data"].get("file_path") or "").strip()
            effective_fp = fp or upstream_fp
            if not effective_fp:
                missing_params.append("file_path")
                errors.append("Local Data adapter requires 'file_path'.")
            elif strict_runtime and not os.path.exists(effective_fp):
                errors.append(f"Local file or folder not found: {effective_fp}")
            return {
                "valid": len(errors) == 0,
                "adapter": "local",
                "spatial_mode": "none",
                "bbox": None,
                "missing_params": missing_params,
                "errors": errors,
            }

        if adapter == "api":
            url = str(cfg.get("url") or "").strip()
            preset = str(cfg.get("api_preset") or "").strip()
            if not url and (not preset or preset.startswith("Custom URL")):
                missing_params.append("url")
                errors.append("API/Protocol Data adapter requires a verified endpoint 'url'.")
            bbox, bbox_err = self.resolve_available_bbox(inputs, cfg)
            if bbox_err:
                errors.append(bbox_err)
            return {
                "valid": len(errors) == 0,
                "adapter": "api",
                "protocol": str(cfg.get("protocol") or "auto").strip().lower(),
                "spatial_mode": "none",
                "bbox": bbox,
                "missing_params": missing_params,
                "errors": errors,
            }

        if adapter == "database":
            provider = str(cfg.get("db_provider") or "sqlite").strip().lower()
            sql = str(cfg.get("sql") or "").strip()
            if provider == "mongodb":
                if not str(cfg.get("mongo_collection") or "").strip():
                    missing_params.append("mongo_collection")
                    errors.append("MongoDB Data adapter requires 'mongo_collection'.")
            elif not sql:
                missing_params.append("sql")
                errors.append("Database Data adapter requires a 'sql' query.")
            return {
                "valid": len(errors) == 0,
                "adapter": "database",
                "db_provider": provider,
                "spatial_mode": "none",
                "bbox": None,
                "missing_params": missing_params,
                "errors": errors,
            }

        if adapter == "cloud_storage":
            provider = str(cfg.get("storage_provider") or "aws_s3").strip().lower()
            bucket = str(cfg.get("bucket") or "").strip()
            if not bucket:
                missing_params.append("bucket")
                errors.append("Cloud Storage adapter requires 'bucket'.")
            return {
                "valid": len(errors) == 0,
                "adapter": "cloud_storage",
                "storage_provider": provider,
                "spatial_mode": "none",
                "bbox": None,
                "missing_params": missing_params,
                "errors": errors,
            }

        # Catalog adapter
        source = str(cfg.get("source") or "").strip()
        if not source:
            missing_params.append("source")
            errors.append("Catalog Data adapter requires a verified 'source'.")
            return {
                "valid": False,
                "adapter": "catalog",
                "spatial_mode": "unknown",
                "bbox": None,
                "missing_params": missing_params,
                "errors": errors,
            }

        collection = str(cfg.get("collection") or "").strip()
        base_cap = self.get_capability(source, "")
        cap = self.get_capability(source, collection)
        if cap is None or base_cap is None:
            valid_keys = ", ".join(s["source"] for s in self.discover_catalog_sources())
            errors.append(f"Unknown catalog source '{source}'. Verified sources: {valid_keys}.")
            return {
                "valid": False,
                "adapter": "catalog",
                "spatial_mode": "unknown",
                "bbox": None,
                "missing_params": ["source"],
                "errors": errors,
            }

        if cap.get("requires_collection") and not collection:
            missing_params.append("collection")
            errors.append(f"Catalog source '{source}' requires a 'collection' (e.g. {', '.join((cap.get('collections') or [])[:4])}).")

        bbox, bbox_err = self.resolve_available_bbox(inputs, cfg)
        if bbox_err:
            errors.append(bbox_err)

        base_spatial_mode = str(base_cap.get("spatial_mode") or "bbox_required")
        # Full-planet bounding boxes on global-capable sources map to native global feed scope.
        if base_spatial_mode in {"global_or_bbox", "none"} and is_global_extent_bbox(bbox):
            bbox = None

        # Generic capability-driven collection resolution:
        # When a provider natively supports global queries (`base_spatial_mode == "global_or_bbox"`)
        # and no regional bbox was supplied, never fail because a regional-only sub-collection override
        # (whose override sets `spatial_mode == "bbox_required"`) was selected; resolve to the provider's
        # verified default global collection automatically.
        spatial_mode = str(cap.get("spatial_mode") or "bbox_required")
        if (
            base_spatial_mode == "global_or_bbox"
            and bbox is None
            and not str(cfg.get("file_path") or "").strip()
            and spatial_mode == "bbox_required"
            and not bool(cfg.get("require_explicit_bbox"))
        ):
            collection = str(base_cap.get("default_collection") or "")
            cap = self.get_capability(source, collection) or base_cap
            spatial_mode = str(cap.get("spatial_mode") or base_spatial_mode)

        if spatial_mode == "bbox_required":
            has_aoi_file = bool(str(cfg.get("file_path") or "").strip())
            if bbox is None and (strict_runtime or not has_aoi_file):
                if "bbox" not in missing_params:
                    missing_params.append("bbox")
                if strict_runtime:
                    errors.append(
                        f"Data source '{source}' ({collection or 'default'}) requires a verified bounding box ('west,south,east,north'), upstream spatial event, or AOI file."
                    )
        elif spatial_mode == "place_or_bbox":
            place_name = str(cfg.get("place_name") or "").strip()
            iso3 = str(cfg.get("iso3") or "").strip()
            if not place_name and not iso3 and bbox is None and strict_runtime:
                missing_params.append("place_name")
                errors.append(
                    f"Query on '{source}' requires either 'place_name' or 'bbox'."
                )
        # When spatial_mode in {"global_or_bbox", "none"}: bbox is strictly optional!

        return {
            "valid": len(errors) == 0,
            "adapter": "catalog",
            "source": source,
            "collection": collection or cap.get("default_collection", ""),
            "capability": cap,
            "spatial_mode": spatial_mode,
            "bbox": bbox,
            "missing_params": missing_params,
            "errors": errors,
        }

    def search(self, intent: str = "", provider: str = "") -> List[Dict[str, Any]]:
        """Search verified runtime data capabilities and registered external APIs."""
        from core.api_registry import DynamicApiRegistry

        needle = str(intent or "").strip().lower()
        provider_needle = str(provider or "").strip().lower()
        rows: List[Dict[str, Any]] = []

        for api in DynamicApiRegistry().get_all_apis():
            haystack = " ".join(str(api.get(k) or "") for k in ("api_id", "title", "description", "domain", "url")).lower()
            if (needle and needle not in haystack) or (provider_needle and provider_needle not in haystack):
                continue
            rows.append({"dataset_id": api.get("api_id"), "provider": api.get("domain", ""), "node_type": "data", "adapter": "api", **api})

        for cap in self.discover():
            haystack = " ".join(
                str(cap.get(k) or "") for k in (
                    "source_type", "title", "description", "category",
                    "collections", "tags", "backends", "protocols",
                )
            ).lower()
            if (needle and needle not in haystack) or (provider_needle and provider_needle not in haystack):
                continue
            rows.append({
                "dataset_id": cap.get("source_type"),
                "provider": cap.get("source_type"),
                "node_type": "data",
                **cap,
            })
        return rows
