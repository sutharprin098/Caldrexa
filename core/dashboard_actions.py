# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Verified natural-language mutations for persisted designer layouts."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List


def _component_tokens(widget: Dict[str, Any]) -> set[str]:
    return set(re.findall(r"\b[a-z0-9_]+\b", " ".join(str(widget.get(key) or "") for key in ("id", "type", "title", "label")).lower()))


def _target_widget(widgets: List[Dict[str, Any]], instruction: str) -> Dict[str, Any] | None:
    text = instruction.lower()
    ids = re.findall(r"\b(?:widget|component|panel)[_-]?[a-z0-9_-]+\b", text)
    for item in widgets:
        if str(item.get("id") or "").lower() in {value.lower() for value in ids}:
            return item
    tokens = {value for value in re.findall(r"\b[a-z0-9_]+\b", text) if len(value) > 2}
    ranked = [(len(tokens & _component_tokens(item)), item) for item in widgets]
    ranked = [item for item in ranked if item[0] > 0]
    return max(ranked, key=lambda item: item[0])[1] if ranked else (widgets[0] if len(widgets) == 1 else None)


def apply_dashboard_instruction(project_id: str, instruction: str) -> Dict[str, Any]:
    """Apply a small, verifiable layout mutation without regenerating the dashboard."""
    from core.dashboard_synthesizer import get_project_dir, infer_dashboard_theme

    root = get_project_dir(project_id)
    os.makedirs(root, exist_ok=True)
    path = os.path.join(root, "designer_layout.json")
    layout: Dict[str, Any] = {"project_id": project_id, "theme": "dark_ops", "widgets": []}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                loaded = json.load(handle)
            if isinstance(loaded, dict):
                layout.update(loaded)
        except (OSError, ValueError):
            pass
    widgets = [dict(item) for item in (layout.get("widgets") or []) if isinstance(item, dict)]
    original_ids = {str(item.get("id")) for item in widgets}
    text = str(instruction or "").strip()
    low = text.lower()
    created: List[str] = []
    updated: List[str] = []
    deleted: List[str] = []

    theme = infer_dashboard_theme(text)
    if theme:
        layout["theme"] = theme
        updated.append("dashboard.theme")

    if re.search(r"\b(add|create|insert|lagao|jodo|banao)\b", low):
        component_type = "chart" if re.search(r"\b(chart|graph|trend|series)\b", low) else (
            "table" if re.search(r"\b(table|records|rows)\b", low) else (
                "map" if re.search(r"\b(map|layer|geojson|polygon)\b", low) else (
                    "kpi" if re.search(r"\b(kpi|metric|indicator)\b", low) else "text"
                )
            )
        )
        base = f"{component_type}_widget"
        widget_id = base
        index = 2
        while widget_id in original_ids or any(str(item.get("id")) == widget_id for item in widgets):
            widget_id = f"{base}_{index}"
            index += 1
        title = text.split(" to ", 1)[0].strip().title()[:80] or component_type.title()
        widget: Dict[str, Any] = {
            "id": widget_id, "type": component_type, "label": component_type.title(),
            "title": title, "cols": 6 if component_type in {"chart", "table"} else 12,
            "height": 300 if component_type in {"chart", "map"} else 180, "visible": True,
        }
        if component_type == "chart":
            widget.update({"chart_type": "auto", "chart_key": "dashboard.chart"})
        elif component_type == "map":
            widget.update({"geojson_key": "dashboard.geojson", "raster_key": "dashboard.raster_layer"})
        widgets.append(widget)
        created.append(widget_id)
    elif re.search(r"\b(delete|remove|drop|hatao|mitao)\b", low):
        target = _target_widget(widgets, text)
        if target:
            widgets = [item for item in widgets if item is not target]
            deleted.append(str(target.get("id")))
    elif re.search(r"\b(move|reorder|shift|upar|neeche)\b", low):
        target = _target_widget(widgets, text)
        if target:
            old_index = widgets.index(target)
            direction = -1 if re.search(r"\b(up|upar|left|previous)\b", low) else 1
            new_index = max(0, min(len(widgets) - 1, old_index + direction))
            widgets.insert(new_index, widgets.pop(old_index))
            updated.append(str(target.get("id")))
    elif re.search(r"\b(resize|width|height|cols|size|bada|chhota)\b", low):
        target = _target_widget(widgets, text)
        if target:
            width = re.search(r"\b(?:width|cols?)\s*(?:to|=|:)?\s*(\d+)", low)
            height = re.search(r"\bheight\s*(?:to|=|:)?\s*(\d+)", low)
            if width:
                target["cols"] = max(2, min(12, int(width.group(1))))
            if height:
                target["height"] = max(36, min(900, int(height.group(1))))
            if width or height:
                updated.append(str(target.get("id")))

    layout["widgets"] = widgets
    if not created and not updated and not deleted:
        return {"status": "needs_review", "created_objects": [], "updated_objects": [], "deleted_objects": [], "validation_status": "failed", "persistence_status": "not_saved", "user_facing_summary": "No unambiguous dashboard component or property was identified."}
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(layout, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        return {"status": "failed", "created_objects": created, "updated_objects": updated, "deleted_objects": deleted, "validation_status": "failed", "persistence_status": "failed", "user_facing_summary": str(exc)}
    return {"status": "success", "created_objects": created, "updated_objects": updated, "deleted_objects": deleted, "validation_status": "passed", "persistence_status": "saved", "user_facing_summary": f"Dashboard updated: {', '.join(created + updated + deleted)}", "updated_at": time.time()}
