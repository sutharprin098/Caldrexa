"""Small, deterministic catalog for geospatial intent-to-source resolution.

The AI may search this registry, but execution still validates the selected
source through the normal Data/API node and provider response checks.
"""

from __future__ import annotations

from typing import Any, Dict, List


DATASET_CATALOG: List[Dict[str, Any]] = [
    {
        "dataset_id": "copernicus_dem_glo_30",
        "intents": ["elevation", "dem", "terrain", "slope", "hillshade"],
        "provider": "planetary_computer",
        "endpoint": "https://planetarycomputer.microsoft.com/api/stac/v1",
        "collection": "cop-dem-glo-30",
        "asset_keys": ["data", "elevation", "dem"],
        "default_crs": "EPSG:4326",
        "auth_type": "signed_public_cog",
        "format": "COG/GeoTIFF",
    },
    {
        "dataset_id": "sentinel_2_l2a",
        "intents": ["satellite", "imagery", "ndvi", "ndwi", "landcover"],
        "provider": "planetary_computer",
        "endpoint": "https://planetarycomputer.microsoft.com/api/stac/v1",
        "collection": "sentinel-2-l2a",
        "asset_keys": ["B04", "B08", "B03", "SCL", "visual"],
        "default_crs": "EPSG:4326",
        "auth_type": "signed_public_cog",
        "format": "COG/JP2",
    },
    {
        "dataset_id": "osm_overpass",
        "intents": ["roads", "buildings", "pois", "waterways", "landuse", "osm"],
        "provider": "openstreetmap",
        "endpoint": "https://overpass-api.de/api/interpreter",
        "collection": "overpass",
        "asset_keys": ["geojson"],
        "default_crs": "EPSG:4326",
        "auth_type": "public_rate_limited",
        "format": "GeoJSON/JSON",
    },
    {
        "dataset_id": "open_meteo_forecast",
        "intents": ["weather", "rain", "temperature", "wind", "solar"],
        "provider": "open_meteo",
        "endpoint": "https://api.open-meteo.com/v1/forecast",
        "collection": "forecast",
        "asset_keys": ["hourly", "daily", "current"],
        "default_crs": "EPSG:4326",
        "auth_type": "none",
        "format": "JSON",
    },
]


def search_catalog(intent: str = "", provider: str = "") -> List[Dict[str, Any]]:
    """Return catalog records matching intent/provider without credentials."""
    needle = str(intent or "").strip().lower()
    provider_needle = str(provider or "").strip().lower()
    rows = []
    for row in DATASET_CATALOG:
        if provider_needle and row["provider"].lower() != provider_needle:
            continue
        if needle and needle not in {x.lower() for x in row["intents"]} and needle not in row["dataset_id"].lower():
            continue
        rows.append(dict(row))
    return rows

