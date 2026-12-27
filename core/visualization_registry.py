# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Extensible visualization capability registry and schema-driven selection."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

SUPPORTED_CHART_TYPES = {
    "line", "bar", "area", "scatter", "pie", "doughnut",
    "histogram", "radar", "heatmap", "bubble",
}


class VisualizationRegistry:
    _components: Dict[str, Dict[str, Any]] = {}

    @classmethod
    def register(
        cls,
        name: str,
        *,
        description: str,
        requires: Optional[List[str]] = None,
        chart_type: str = "",
    ) -> None:
        cls._components[name] = {
            "name": name,
            "description": description,
            "requires": list(requires or []),
            "chart_type": chart_type,
        }

    @classmethod
    def catalog(cls) -> List[Dict[str, Any]]:
        return [dict(item) for item in cls._components.values()]

    @classmethod
    def choose(cls, sample: Optional[Dict[str, Any]] = None, requested: str = "") -> Dict[str, Any]:
        data = sample if isinstance(sample, dict) else {}
        metrics = data.get("metrics") if isinstance(data.get("metrics"), dict) else {}
        chart = data.get("chart") if isinstance(data.get("chart"), dict) else {}
        labels = chart.get("labels") if isinstance(chart.get("labels"), list) else []
        values = chart.get("values") if isinstance(chart.get("values"), list) else []
        geojson = data.get("geojson") if isinstance(data.get("geojson"), dict) else {}
        table = data.get("table") if isinstance(data.get("table"), list) else []
        numeric_metrics = [v for v in metrics.values() if isinstance(v, (int, float)) and not isinstance(v, bool)]

        req_clean = (requested or "").strip().lower()
        if req_clean and (
            req_clean in SUPPORTED_CHART_TYPES
            or any(item.get("chart_type") == req_clean for item in cls._components.values())
        ):
            chart_type = req_clean
        elif len(labels) > 1 and len(labels) == len(values):
            chart_type = "line" if _looks_temporal(labels) else "bar"
        elif numeric_metrics:
            chart_type = "bar"
        else:
            chart_type = "none"

        components: List[str] = []
        if geojson.get("type") == "FeatureCollection":
            components.append("map")
        if metrics:
            components.append("metric_cards")
        if chart_type != "none":
            components.append("chart")
        if table:
            components.append("table")
        if data.get("verigeo_reports") or data.get("verification"):
            components.append("verigeo_badge")
        if data.get("alerts"):
            components.append("alert_feed")
        return {
            "chart_type": chart_type,
            "components": components,
            "schema": {
                "metrics": list(metrics),
                "labels": len(labels),
                "values": len(values),
                "features": len(geojson.get("features") or []) if isinstance(geojson.get("features"), list) else 0,
                "rows": len(table),
            },
        }


def _looks_temporal(labels: List[Any]) -> bool:
    if not labels:
        return False
    parsed = 0
    for label in labels[:10]:
        text = str(label)
        if any(ch in text for ch in ("-", "/", ":", "T")) and any(char.isdigit() for char in text):
            parsed += 1
    return parsed >= max(1, len(labels[:10]) // 2)


VisualizationRegistry.register("map", description="Interactive GeoJSON vector & raster overlay map with auto-fit bounds", requires=["geojson"])
VisualizationRegistry.register("interactive_map", description="Interactive map with layer toggles and legends", requires=["geojson"])
VisualizationRegistry.register("metric_cards", description="Data-bound KPI cards", requires=["metrics"])
VisualizationRegistry.register("kpi_grid", description="Responsive KPI summary grid", requires=["metrics"])
VisualizationRegistry.register("chart", description="Data-driven Chart.js visualization (line/bar/area/scatter/pie/doughnut/radar/histogram)", requires=["chart"], chart_type="bar")
VisualizationRegistry.register("table", description="Searchable, sortable tabular records", requires=["table"])
VisualizationRegistry.register("data_table", description="Full interactive data table", requires=["table"])
VisualizationRegistry.register("timeline", description="Temporal event/observation timeline", requires=["timeline"])
VisualizationRegistry.register("filter_bar", description="Interactive cross-component attribute filter controls", requires=[])
VisualizationRegistry.register("alert_feed", description="Live triggered alerts feed", requires=["alerts"])
VisualizationRegistry.register("verigeo_badge", description="Live VeriGeo Scientific Verification Record status panel", requires=["verigeo_reports"])
VisualizationRegistry.register("custom_panel", description="Custom user-defined HTML/Markdown summary panel", requires=[])
