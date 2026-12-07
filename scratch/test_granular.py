# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import re

def decompose_prompt_granular(prompt: str):
    p_lower = prompt.lower()
    stages = []
    
    # 1. Ingestion Stage
    url_match = re.search(r"https?://[^\s,\"\']+", prompt)
    if url_match:
        stages.append({
            "title": "Live API Telemetry Stream",
            "role": "Live API Telemetry Stream",
            "intent": f"Poll live data stream from {url_match.group(0)}",
            "category": "Data Ingestion",
            "category_color": "#0284C7",
            "studio_type": "analytics_studio",
            "endpoint_url": url_match.group(0)
        })
    elif any(w in p_lower for w in ["sentinel", "landsat", "gee", "earth engine", "satellite", "copernicus"]):
        stages.append({
            "title": "Google Earth Engine (GEE) Ingestion",
            "role": "Google Earth Engine (GEE) Sentinel-2 Ingestion",
            "intent": "Ingest multi-temporal Sentinel-2 MSI surface reflectance imagery via GEE API",
            "category": "Satellite Ingestion",
            "category_color": "#0284C7",
            "studio_type": "image_viewer_studio"
        })
    elif any(w in p_lower for w in ["drone", "uav", "aerial", "ortho"]):
        stages.append({
            "title": "Drone Aerial Orthomosaic Ingestion",
            "role": "Drone Aerial Ingestion",
            "intent": "Ingest high-resolution aerial imagery tiles and extract spatial metadata",
            "category": "Aerial Ingestion",
            "category_color": "#0284C7",
            "studio_type": "image_viewer_studio"
        })
    else:
        stages.append({
            "title": "Custom Imagery and Sensor Ingestion",
            "role": "Custom Imagery and Sensor Ingestion",
            "intent": f"Ingest spatial rasters, telemetry, and datasets for {prompt}",
            "category": "Data Ingestion",
            "category_color": "#0284C7",
            "studio_type": "image_viewer_studio"
        })

    # 2. Pre-processing / Cloud Filter / Quality Assurance
    if any(w in p_lower for w in ["filter", "cloud", "qa", "mask", "clean", "clip", "aoi", "bounds", "sentinel", "landsat", "satellite"]):
        stages.append({
            "title": "Cloud Masking & Radiometric Filter",
            "role": "Cloud Masking and Quality Assurance",
            "intent": "Filter cloudy pixels (< 15%), mask shadow artifacts, and clip to AOI boundary",
            "category": "Preprocessing & QA",
            "category_color": "#059669",
            "studio_type": "analytics_studio"
        })

    # 3. Spectral Index / Band Calculation
    if any(w in p_lower for w in ["nbr", "dnbr", "burn", "fire"]):
        stages.append({
            "title": "Normalized Burn Ratio (NBR) Engine",
            "role": "Normalized Burn Ratio (NBR) Calculation",
            "intent": "Compute pre-fire and post-fire NBR = (B8 - B12) / (B8 + B12)",
            "category": "Spectral Math",
            "category_color": "#10B981",
            "studio_type": "analytics_studio"
        })
        stages.append({
            "title": "Multi-Temporal dNBR Severity Stratification",
            "role": "Multi-Temporal dNBR Burn Severity Engine",
            "intent": "Calculate differenced dNBR = NBR_pre - NBR_post and classify into USGS severity levels",
            "category": "Classification & Modeling",
            "category_color": "#8B5CF6",
            "studio_type": "analytics_studio"
        })
    elif any(w in p_lower for w in ["ndvi", "vegetation", "crop", "biomass"]):
        stages.append({
            "title": "NDVI Spectral Biomass Engine",
            "role": "NDVI Spectral Biomass and Crop Health Engine",
            "intent": "Compute Normalized Difference Vegetation Index (B8 - B4) / (B8 + B4)",
            "category": "Spectral Math",
            "category_color": "#10B981",
            "studio_type": "analytics_studio"
        })
        stages.append({
            "title": "Vegetation Stress Classification & Thresholding",
            "role": "Dynamic Spatial Analytics and Classification",
            "intent": "Segment stressed crop clusters (NDVI < 0.25) and calculate anomaly footprint in hectares",
            "category": "Classification & Modeling",
            "category_color": "#8B5CF6",
            "studio_type": "analytics_studio"
        })
    elif any(w in p_lower for w in ["ndwi", "water", "flood", "glof", "lake"]):
        stages.append({
            "title": "NDWI Spectral Water Index Engine",
            "role": "NDWI Glacial Lake and Water Delineation Engine",
            "intent": "Compute Normalized Difference Water Index (B3 - B8) / (B3 + B8)",
            "category": "Spectral Math",
            "category_color": "#10B981",
            "studio_type": "analytics_studio"
        })
        stages.append({
            "title": "Glacial Lake / Flood Boundary Segmentation",
            "role": "Dynamic Spatial Analytics and Classification",
            "intent": "Extract water perimeter polygon contours and track surface area expansion rate",
            "category": "Classification & Modeling",
            "category_color": "#8B5CF6",
            "studio_type": "analytics_studio"
        })
    elif any(w in p_lower for w in ["yolo", "detect", "train", "ai", "segment"]):
        stages.append({
            "title": "Local Deep Learning Inference / YOLO",
            "role": "Local AI Model Training and Fine-Tuning",
            "intent": "Run neural object detection and segmentation on high-res sensor tiles",
            "category": "AI Inference",
            "category_color": "#8B5CF6",
            "studio_type": "training_studio"
        })
    elif url_match:
        stages.append({
            "title": "Telemetry Analytics & Rate of Change Engine",
            "role": "Dynamic Matrix Algebra Engine",
            "intent": "Compute numerical delta, percentage rate-of-change, and rolling moving average",
            "category": "Telemetry Processing",
            "category_color": "#10B981",
            "studio_type": "analytics_studio"
        })
    else:
        stages.append({
            "title": "Dynamic Spatial Analytics Engine",
            "role": "Dynamic Spatial Analytics and Classification",
            "intent": "Perform spatial matrix transformations, statistical clustering, and raster algebra",
            "category": "Spatial Processing",
            "category_color": "#10B981",
            "studio_type": "analytics_studio"
        })

    # 4. Trigger / Alerting
    if any(w in p_lower for w in ["alert", "email", "webhook", "slack", "telegram", "notify", "warn", "drop", "threshold"]):
        stages.append({
            "title": "Autonomous Event Trigger and Alert Dispatcher",
            "role": "Autonomous Event Trigger and Alert",
            "intent": "Evaluate condition threshold; dispatch REST webhook, Slack message, or SMS/email payload",
            "category": "Event & Alert",
            "category_color": "#F59E0B",
            "studio_type": "trigger_studio"
        })

    # 5. Export / Vectorization / Cartography
    if any(w in p_lower for w in ["export", "geojson", "shapefile", "vector", "polygon", "map", "carto", "pdf", "burn", "ndvi", "water", "flood"]):
        stages.append({
            "title": "High-Resolution Spatial Carto and Vector Export",
            "role": "High-Resolution Spatial Carto and Vector Export",
            "intent": "Export vectorized GeoJSON FeatureCollection perimeter and generate high-res spatial cartography",
            "category": "Vector & Carto Export",
            "category_color": "#EC4899",
            "studio_type": "analytics_studio"
        })

    # 6. Dashboard / Live Studio
    if any(w in p_lower for w in ["dashboard", "ui", "view", "studio", "interactive"]) or len(stages) < 4:
        stages.append({
            "title": "Interactive Results and Analytics Dashboard",
            "role": "Interactive Results and Export Studio",
            "intent": "Render real-time telemetry dashboard, inspection controls, and interactive layer viewer",
            "category": "Interactive Studio",
            "category_color": "#6366F1",
            "studio_type": "analytics_studio"
        })

    return stages

test1 = "Ingest pre-fire and post-fire Sentinel-2 imagery, compute Normalized Burn Ratio NBR, calculate dNBR difference raster, classify burn severity into USGS levels, and export GeoJSON disaster polygon"
stages1 = decompose_prompt_granular(test1)
print(f"Test 1 (Sentinel dNBR) -> {len(stages1)} stages:")
for i, s in enumerate(stages1):
    print(f"  {i+1}. {s['title']} ({s['category']})")

test2 = "Poll live Bitcoin price from https://api.coindesk.com/v1/bpi/currentprice.json every 60 seconds, evaluate rate of change, and trigger an alert if price drops by more than 2 percent"
stages2 = decompose_prompt_granular(test2)
print(f"\nTest 2 (Bitcoin Poll) -> {len(stages2)} stages:")
for i, s in enumerate(stages2):
    print(f"  {i+1}. {s['title']} ({s['category']})")
