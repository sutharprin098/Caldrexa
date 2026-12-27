# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Compatibility view over runtime-discovered geospatial capabilities."""

from __future__ import annotations

from typing import Any, Dict, List


def search_catalog(intent: str = "", provider: str = "") -> List[Dict[str, Any]]:
    """Search verified runtime capabilities without inventing a data source."""
    from core.api_registry import DynamicApiRegistry
    from core.nodes.base import NodeRegistry

    needle = str(intent or "").strip().lower()
    provider_needle = str(provider or "").strip().lower()
    rows: List[Dict[str, Any]] = []
    for api in DynamicApiRegistry().get_all_apis():
        haystack = " ".join(str(api.get(key) or "") for key in ("api_id", "title", "description", "domain", "url")).lower()
        if (needle and needle not in haystack) or (provider_needle and provider_needle not in haystack):
            continue
        rows.append({"dataset_id": api.get("api_id"), "provider": api.get("domain", ""), **api})

    NodeRegistry.load_builtins()
    for node in NodeRegistry.get_catalog(include_extended=True):
        if str(node.get("category") or "").lower() not in {"input", "data"}:
            continue
        haystack = " ".join(str(node.get(key) or "") for key in ("node_type", "title", "description", "capabilities")).lower()
        if (needle and needle not in haystack) or (provider_needle and provider_needle not in haystack):
            continue
        rows.append({"dataset_id": node.get("node_type"), "provider": "registered_node", "node_type": node.get("node_type"), "capabilities": node.get("capabilities", [])})
    return rows


DATASET_CATALOG: List[Dict[str, Any]] = []
