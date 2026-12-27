# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import sys
import json
import time
import numpy as np
import rasterio
from rasterio.transform import from_bounds
import rasterio.features
from shapely.geometry import shape, mapping
import geopandas as gpd

class ScientificBurnSeverityEngine:
    def __init__(self, output_dir=None):
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.output_dir = output_dir or os.path.join(base_dir, "data", "exports")
        os.makedirs(self.output_dir, exist_ok=True)

    @staticmethod
    def calculate_nbr(nir, swir):
        denominator = nir + swir
        denominator = np.where(denominator == 0, 1e-6, denominator)
        return (nir - swir) / denominator

    @staticmethod
    def calculate_dnbr(nbr_pre, nbr_post, scale_factor=1000.0, offset=0.0):
        return (nbr_pre - nbr_post) * scale_factor + offset

    @staticmethod
    def calculate_rdnbr(dnbr, nbr_pre):
        nbr_pre_abs = np.abs(nbr_pre)
        divisor = np.sqrt(np.where(nbr_pre_abs == 0, 1e-6, nbr_pre_abs))
        return dnbr / (divisor + 1e-6)

    @staticmethod
    def calculate_rbr(dnbr, nbr_pre):
        return dnbr / (nbr_pre + 1.001)

    @staticmethod
    def calculate_bai(red, nir):
        diff_red = 0.1 - red
        diff_nir = 0.06 - nir
        denom = (diff_red ** 2) + (diff_nir ** 2)
        denom = np.where(denom == 0, 1e-6, denom)
        return 1.0 / denom

    @staticmethod
    def calculate_mirbi(swir1, swir2):
        return 10.0 * swir2 - 9.8 * swir1 + 2.0

    @staticmethod
    def classify_usgs_firemon(dnbr):
        classified = np.zeros(dnbr.shape, dtype=np.uint8)
        classified[dnbr < 100] = 1
        classified[(dnbr >= 100) & (dnbr < 270)] = 2
        classified[(dnbr >= 270) & (dnbr < 440)] = 3
        classified[(dnbr >= 440) & (dnbr < 660)] = 4
        classified[dnbr >= 660] = 5
        return classified

    def process_and_export(self, pre_nir, pre_swir, post_nir, post_swir, bbox, crs="EPSG:4326"):
        min_lon, min_lat, max_lon, max_lat = bbox
        height, width = pre_nir.shape

        nbr_pre = self.calculate_nbr(pre_nir, pre_swir)
        nbr_post = self.calculate_nbr(post_nir, post_swir)
        dnbr = self.calculate_dnbr(nbr_pre, nbr_post, scale_factor=1000.0)
        rdnbr = self.calculate_rdnbr(dnbr, nbr_pre)
        rbr = self.calculate_rbr(dnbr, nbr_pre)
        classified = self.classify_usgs_firemon(dnbr)

        transform = from_bounds(min_lon, min_lat, max_lon, max_lat, width, height)

        dnbr_geotiff = os.path.join(self.output_dir, "caldrexa_dnbr_continuous.tif")
        with rasterio.open(
            dnbr_geotiff, "w",
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype=rasterio.float32,
            crs=crs,
            transform=transform,
            compress="deflate"
        ) as dst:
            dst.write(dnbr.astype(np.float32), 1)

        classified_geotiff = os.path.join(self.output_dir, "caldrexa_burn_severity_classified.tif")
        with rasterio.open(
            classified_geotiff, "w",
            driver="GTiff",
            height=height,
            width=width,
            count=1,
            dtype=rasterio.uint8,
            crs=crs,
            transform=transform,
            compress="deflate"
        ) as dst:
            dst.write(classified, 1)

        mask = classified >= 2
        shapes_gen = rasterio.features.shapes(classified, mask=mask, transform=transform)

        features = []
        class_names = {
            1: "Unburned",
            2: "Low Severity",
            3: "Moderate-Low Severity",
            4: "Moderate-High Severity",
            5: "High Severity"
        }

        deg_to_km = 111.0
        lat_mid = (min_lat + max_lat) / 2.0
        deg_lon_km = deg_to_km * np.cos(np.radians(lat_mid))
        pixel_area_ha = ((max_lon - min_lon) / width * deg_lon_km) * ((max_lat - min_lat) / height * deg_to_km) * 100.0

        for geom, val in shapes_gen:
            val = int(val)
            s_geom = shape(geom)
            if s_geom.area > 0:
                features.append({
                    "type": "Feature",
                    "geometry": mapping(s_geom),
                    "properties": {
                        "severity_code": val,
                        "severity_class": class_names.get(val, "Unknown"),
                        "area_ha": round(s_geom.area * (deg_lon_km * deg_to_km * 100.0), 3)
                    }
                })

        geojson_path = os.path.join(self.output_dir, "caldrexa_burn_scar_polygons.geojson")
        geojson_data = {
            "type": "FeatureCollection",
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
            "features": features
        }
        with open(geojson_path, "w", encoding="utf-8") as f:
            json.dump(geojson_data, f, indent=2)

        total_pixels = dnbr.size
        severity_stats = {}
        for code, label in class_names.items():
            count = int(np.sum(classified == code))
            pct = round((count / total_pixels) * 100.0, 2)
            ha = round(count * pixel_area_ha, 2)
            severity_stats[label] = {
                "pixel_count": count,
                "percentage": pct,
                "area_hectares": ha
            }

        total_burned_ha = sum(severity_stats[k]["area_hectares"] for k in severity_stats if k != "Unburned")

        metrics_path = os.path.join(self.output_dir, "caldrexa_scientific_metrics.json")
        metrics = {
            "algorithm_standards": {
                "nbr_citation": "Key and Benson (2006) USGS FIREMON",
                "rdnbr_citation": "Miller and Thode (2007) Remote Sensing of Environment",
                "rbr_citation": "Parks et al. (2014) Remote Sensing",
                "classification_standard": "USGS Fire Effects Monitoring and Inventory Protocol"
            },
            "bounding_box": bbox,
            "crs": crs,
            "spatial_resolution": f"{width}x{height}",
            "indices_statistics": {
                "dnbr": {
                    "min": round(float(np.min(dnbr)), 2),
                    "max": round(float(np.max(dnbr)), 2),
                    "mean": round(float(np.mean(dnbr)), 2),
                    "std": round(float(np.std(dnbr)), 2)
                },
                "rdnbr": {
                    "min": round(float(np.min(rdnbr)), 2),
                    "max": round(float(np.max(rdnbr)), 2),
                    "mean": round(float(np.mean(rdnbr)), 2)
                },
                "rbr": {
                    "min": round(float(np.min(rbr)), 2),
                    "max": round(float(np.max(rbr)), 2),
                    "mean": round(float(np.mean(rbr)), 2)
                }
            },
            "severity_breakdown": severity_stats,
            "total_burned_area_hectares": round(total_burned_ha, 2),
            "artifacts_generated": {
                "geotiff_continuous_dnbr": dnbr_geotiff,
                "geotiff_classified_severity": classified_geotiff,
                "geojson_burn_polygons": geojson_path
            }
        }

        with open(metrics_path, "w", encoding="utf-8") as f:
            json.dump(metrics, f, indent=2)

        return metrics
