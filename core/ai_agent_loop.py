# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

"""Schema-aware AI workflow agent helpers (n8n-style catalog validation + structured actions)."""

from __future__ import annotations

import json
import re
import logging
from typing import Any, Dict, List, Optional

from core.nodes.base import NodeRegistry

logger = logging.getLogger(__name__)


def get_compact_node_catalog() -> List[Dict[str, Any]]:
    """Return a compact, LLM-ready node catalog with exact config_schema keys and ports."""
    NodeRegistry.load_builtins()
    catalog = NodeRegistry.get_catalog(include_extended=True)
    compact: List[Dict[str, Any]] = []
    def _port(port: Dict[str, Any]) -> Dict[str, Any]:
        value = str(port.get("port_type", "any")).lower().split(".")[-1]
        return {"name": port.get("name"), "port_type": value, "required": bool(port.get("required", True)), "description": port.get("description", "")}

    for entry in catalog:
        fields = [
            {
                "name": f.get("name"),
                "type": f.get("field_type"),
                "default": f.get("default"),
                "required": bool(f.get("required", False)),
                "description": f.get("description", ""),
                **({"options": f.get("options")} if f.get("options") else {}),
            }
            for f in (entry.get("config_schema") or [])
        ]
        compact.append({
            "node_type": entry.get("node_type"),
            "title": entry.get("title"),
            "category": entry.get("category"),
            "description": entry.get("description", ""),
            "capabilities": entry.get("capabilities", []),
            "dependencies": entry.get("dependencies", []),
            "execution_requirements": entry.get("execution_requirements", {}),
            "inputs": [
                _port(p)
                for p in (entry.get("inputs") or [])
            ],
            "outputs": [
                _port(p)
                for p in (entry.get("outputs") or [])
            ],
            "config_fields": fields,
        })
    return compact


SUPPORTED_DATA_SOURCES: Dict[str, List[str]] = {
    "planetary_computer": ["sentinel-2-l2a", "landsat-c2-l2", "sentinel-1-rtc", "cop-dem-glo-30", "cop-dem-glo-90", "nasadem", "esa-worldcover"],
    "aws_earth_search": ["sentinel-2-l2a", "sentinel-2-l1c", "sentinel-1-grd", "landsat-c2-l2", "cop-dem-glo-30"],
    "open_meteo": ["forecast", "temperature_rain", "wind_gusts", "humidity_pressure", "soil_moisture", "solar_radiation", "hourly_all"],
    "open_meteo_aqi": ["us_aqi", "pm2_5", "pm10", "air_quality"],
    "open_meteo_flood": ["river_discharge", "river_discharge_mean", "river_discharge_max"],
    "open_meteo_air_quality": ["pm2_5_aqi", "pm10_co_no2", "ozone_so2", "dust_uv_index", "european_aqi"],
    "usgs_feeds": ["bbox_query", "all_day", "m2.5_day", "m4.5_day", "significant_day", "all_week", "all_month"],
    "nasa_eonet": ["all", "wildfires", "floods", "severeStorms", "volcanoes", "landslides", "drought"],
    "openstreetmap": ["amenity", "natural=water", "waterway=river", "landuse=forest", "highway", "building", "boundary", "park"],
    "esri_world_imagery": ["world_imagery_z17", "world_imagery_z18"],
    "wikipedia_geo": ["radius_5km", "radius_10km", "radius_25km"],
    "gee": ["COPERNICUS/S2_SR_HARMONIZED", "COPERNICUS/S1_GRD", "USGS/SRTMGL1_003"],
    "local_files": ["auto", "geojson", "shapefile_shp", "kmz_kml", "csv_json"],
}


def validate_workflow_against_catalog(
    nodes: List[Dict[str, Any]],
    edges: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Validate AI-generated nodes and edges against registered NodeRegistry schemas."""
    NodeRegistry.load_builtins()
    catalog = {e["node_type"]: e for e in NodeRegistry.get_catalog(include_extended=True)}
    errors: List[str] = []
    node_ids = set()

    for n in nodes or []:
        nid = str(n.get("id") or "").strip()
        if not nid:
            errors.append("Every node must have a non-empty 'id'.")
            continue
        node_ids.add(nid)
        ntype = n.get("type") or (n.get("data") or {}).get("node_type")
        if ntype not in catalog:
            errors.append(f"Node '{nid}' uses unregistered type '{ntype}'.")
            continue
        schema = catalog[ntype]
        cfg = (n.get("data") or {}).get("config") or n.get("parameters") or {}
        if not isinstance(cfg, dict):
            errors.append(f"Node '{nid}' config must be an object.")
            continue
        if ntype == "data_source":
            src = str(cfg.get("source") or "").strip()
            if src not in SUPPORTED_DATA_SOURCES:
                errors.append(
                    f"Node '{nid}' (data_source) uses unknown source '{src}'. "
                    f"Valid sources: {', '.join(SUPPORTED_DATA_SOURCES.keys())}."
                )
        for field in (schema.get("config_schema") or []):
            if field.get("required") and not cfg.get(field.get("name")) and field.get("default") is None:
                errors.append(f"Node '{nid}' ({ntype}) is missing required config '{field.get('name')}'.")

        # Named ports are part of the node contract.  Unknown handles usually
        # indicate a model hallucination or a stale editor edge.
        known_inputs = {p.get("name") for p in (schema.get("inputs") or [])}
        known_outputs = {p.get("name") for p in (schema.get("outputs") or [])}
        for edge in edges or []:
            if str(edge.get("source") or "") == nid:
                port = edge.get("sourceHandle") or edge.get("source_port")
                # React Flow's legacy edge shape omitted handles; normalization
                # represents that omission as output/input.  Keep that
                # backwards-compatible shorthand while validating named ports.
                if port and port != "output" and port not in known_outputs:
                    errors.append(f"Node '{nid}' has no output port '{port}'.")
            if str(edge.get("target") or "") == nid:
                port = edge.get("targetHandle") or edge.get("target_port")
                if port and port != "input" and port not in known_inputs:
                    errors.append(f"Node '{nid}' has no input port '{port}'.")

    for e in edges or []:
        src = str(e.get("source") or "").strip()
        tgt = str(e.get("target") or "").strip()
        if src not in node_ids or tgt not in node_ids:
            errors.append(f"Edge '{src}' -> '{tgt}' references a non-existent node.")

    # Check typed connections when both endpoints expose named ports. ANY is
    # the intentional escape hatch for transformation and custom nodes.
    by_id = {str(n.get("id")): n for n in nodes or []}
    for e in edges or []:
        edge_src = str(e.get("source") or "").strip()
        edge_tgt = str(e.get("target") or "").strip()
        src_node, tgt_node = by_id.get(edge_src), by_id.get(edge_tgt)
        if not src_node or not tgt_node:
            continue
        src_schema = catalog.get(src_node.get("type"), {})
        tgt_schema = catalog.get(tgt_node.get("type"), {})
        src_port = e.get("sourceHandle") or e.get("source_port")
        tgt_port = e.get("targetHandle") or e.get("target_port")
        if src_port in (None, "output") or tgt_port in (None, "input"):
            continue
        src_def = next((p for p in src_schema.get("outputs", []) if p.get("name") == src_port), None)
        tgt_def = next((p for p in tgt_schema.get("inputs", []) if p.get("name") == tgt_port), None)
        if src_def and tgt_def:
            src_type = str(src_def.get("port_type", "any")).lower().split(".")[-1]
            tgt_type = str(tgt_def.get("port_type", "any")).lower().split(".")[-1]
            if src_type != tgt_type and "any" not in {src_type, tgt_type}:
                errors.append(
                    f"Edge '{edge_src}->{edge_tgt}' is incompatible: {src_port} ({src_type}) -> {tgt_port} ({tgt_type})."
                )

    # Required ports must be wired. Build per-target sets accurately so ports
    # on one node never leak into another node's validation.
    incoming_ports: Dict[str, set] = {}
    for edge in edges or []:
        tgt_id = str(edge.get("target") or "").strip()
        if not tgt_id:
            continue
        port_name = edge.get("targetHandle") or edge.get("target_port") or "input"
        incoming_ports.setdefault(tgt_id, set()).add(port_name)
    for node in nodes or []:
        node_id = str(node.get("id"))
        node_type = node.get("type") or (node.get("data") or {}).get("node_type")
        schema = catalog.get(node_type, {})
        connected = incoming_ports.get(node_id, set())
        # Legacy edges without handles bind to the node's sole input port.
        if "input" in connected and len(schema.get("inputs", []) or []) == 1:
            connected = connected | {schema["inputs"][0].get("name")}
        for port in schema.get("inputs", []) or []:
            if port.get("required", True) and port.get("name") not in connected:
                errors.append(f"Node '{node_id}' is missing a connection to required input '{port.get('name')}'.")

    return {"valid": len(errors) == 0, "errors": errors}


def parse_structured_actions(raw_text: str) -> List[Dict[str, Any]]:
    """Parse <caldrexa-action type="...">...</caldrexa-action> blocks (bolt/dyad style)."""
    actions: List[Dict[str, Any]] = []
    pattern = re.compile(
        r'<caldrexa-action\s+type="([^"]+)"(?:\s+path="([^"]*)")?\s*>(.*?)</caldrexa-action>',
        re.DOTALL | re.IGNORECASE,
    )
    for m in pattern.finditer(raw_text or ""):
        atype = m.group(1).strip()
        apath = (m.group(2) or "").strip()
        body = m.group(3).strip()
        parsed_body: Any = body
        if body.startswith("{") or body.startswith("["):
            try:
                parsed_body = json.loads(body)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                logger.warning("Invalid structured action payload for '%s': %s", atype, exc)
        actions.append({"type": atype, "path": apath, "payload": parsed_body})
    return actions
