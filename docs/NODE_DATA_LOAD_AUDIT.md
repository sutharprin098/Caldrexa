# Caldrexa node data/load audit

## Verification snapshot

- Command: `pytest -q --disable-warnings --maxfail=1`
- Result: **130 passed, 2 warnings, 7 subtests passed**
- Live Copernicus smoke test: `cop-dem-glo-30` returned **2** intersecting tiles for `77.05,31.80,77.70,32.55`; both COG windows verified, **43,047,847 bytes** downloaded, and a **21,523,425-byte** mosaic was created. The resulting GeoTIFF is `2340 x 2701`, EPSG:4326, with bounds `77.04986,31.79986,77.69986,32.55014`.
- Runtime: 126.54 seconds
- Scope: current `core/nodes/pipeline_nodes.py` registry and the existing integration/unit test suite.

## Registered nodes and evidence

| Node | Real input/output contract | Current evidence / limit |
|---|---|---|
| Trigger | Event JSON -> event JSON | Queue/node tests; no external payload limit beyond JSON request size. |
| Data | STAC/feeds/files -> GeoJSON + verified assets | Real-data tests; STAC search is capped at 100 items, raster downloads at 50 per run. DEM defaults to all intersecting tiles and selects elevation/data assets. |
| Storage | Data -> project-scoped persisted artifact | Queue/integration tests; bounded by available disk and file size. |
| Python Process | One or more datasets -> cleaned/combined GeoJSON, metrics, tables | Queue/integration tests; invalid geometry and duplicate features are removed and counted. |
| Dashboard | Result -> live dashboard snapshot/artifact | Dashboard navigation and hardening tests; payload is snapshot-based, not an unbounded in-memory stream. |
| Alert | Result/metrics -> alert record | Production/hardening coverage; alert history is project scoped. |
| HTTP / API Request | HTTP response -> JSON/text data | Secure API tests; uses configured request timeouts and validation. |
| Replicate SAM3 | Raster/image -> model result | Secure/provider tests; requires explicit `REPLICATE_API_TOKEN`. |
| Condition Branch | Input -> selected branch | Queue/engine coverage; branch evaluation is deterministic. |
| AI Prompt | Input -> text/JSON/code response | `test_ai_prompt_fallback.py`; text mode has deterministic fallback, structured/code modes remain strict. |
| Supabase Database | Records -> query/write result | Secure API/cloud tests; requires configured credentials. |
| Local Raster | Local raster -> raster metadata/preview | `test_local_data_vector.py` and raster tests; bounded by local disk and rasterio/GDAL memory. |

`ApiRequestNode` is the HTTP node specialization and is included in that row.

## Raster/tile behavior

For DEM collections (`cop-dem-*`, `nasadem`, `alos-dem`):

1. The AOI file/event bbox is used before the configured fallback bbox.
2. The STAC request is expanded to 100 results so a boundary spanning multiple tiles is not truncated to the UI preview count.
3. The default download setting is `all`; the runtime safety ceiling is 50 assets per run.
4. DEM asset selection prefers `data`, `elevation`, or `dem`, avoiding thumbnail/preview assets.
5. Verified downloads are cached and reused when source URL and AOI match.

The output exposes both the verified tile list (`raster_layers` / `downloaded_assets`) and, when two or more GeoTIFF tiles are present, a single verified `mosaic_layer` / `raster_layer` GeoTIFF created with rasterio merge. The mosaic manifest retains the source asset IDs for provenance.

## Known load boundaries

- STAC query: maximum 100 returned scenes/items.
- Raster assets per node run: maximum 50.
- OSM dense query batch: minimum requested batch is raised to 100 features, subject to provider/timeout limits.
- Dashboard: latest snapshot plus project manifests; it does not retain an unbounded run payload in the browser.
- External providers: practical limits remain provider rate limits, network timeout, credentials, and local disk/RAM.

These limits are explicit safeguards, not claims about the maximum capacity of the machine or provider.
