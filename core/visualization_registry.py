# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Extensible visualization capability registry and data-driven selection."""

from __future__ import annotations

from typing import Any, Dict, List, Optional


class VisualizationRegistry:
    _components: Dict[str, Dict[str, Any]] = {}

    @classmethod
    def register(cls, name: str, *, description: str, requires: Optional[List[str]] = None, chart_type: str = "") -> None:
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
        if requested and any(item.get("chart_type") == requested for item in cls._components.values()):
            chart_type = requested
        elif len(labels) > 1 and len(labels) == len(values):
            chart_type = "line" if _looks_temporal(labels) else "bar"
        elif numeric_metrics:
            chart_type = "bar"
        else:
            chart_type = "none"
        components = []
        if geojson.get("type") == "FeatureCollection":
            components.append("map")
        if metrics:
            components.append("metric_cards")
        if chart_type != "none":
            components.append("chart")
        if table:
            components.append("table")
        return {"chart_type": chart_type, "components": components, "schema": {"metrics": list(metrics), "labels": len(labels), "values": len(values), "features": len(geojson.get("features") or []) if isinstance(geojson.get("features"), list) else 0, "rows": len(table)}}


def _looks_temporal(labels: List[Any]) -> bool:
    if not labels:
        return False
    parsed = 0
    for label in labels[:10]:
        text = str(label)
        if any(ch in text for ch in ("-", "/", ":", "T")) and any(char.isdigit() for char in text):
            parsed += 1
    return parsed >= max(1, len(labels[:10]) // 2)


VisualizationRegistry.register("map", description="GeoJSON feature map", requires=["geojson"])
VisualizationRegistry.register("metric_cards", description="Numeric KPI cards", requires=["metrics"])
VisualizationRegistry.register("chart", description="Data-driven chart from labels and values", requires=["chart"])
VisualizationRegistry.register("table", description="Tabular records", requires=["table"])

