# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
"""Runtime-discoverable data source capabilities.

Built-in adapters may exist for compatibility, but planners receive this
registry (including environment/configured extensions) instead of a baked-in
provider list.
"""

import json
import os
from typing import Any, Dict, List


class DataSourceRegistry:
    def discover(self) -> List[Dict[str, Any]]:
        values: List[Dict[str, Any]] = []
        raw = os.getenv("CALDREXA_DATA_SOURCES", "")
        if raw:
            try:
                decoded = json.loads(raw)
                if isinstance(decoded, list):
                    values.extend(item for item in decoded if isinstance(item, dict) and item.get("source_type"))
            except json.JSONDecodeError:
                pass
        # Adapter metadata is discovered from the node registry. Collections
        # are deliberately open-ended and may be supplied by the user/model or
        # a remote catalog probe; no city/provider keyword table is used.
        from core.nodes.base import NodeRegistry
        NodeRegistry.load_builtins()
        for item in NodeRegistry.get_catalog(include_extended=True):
            ntype = item.get("node_type")
            if ntype in {"data_source", "local_data", "http_request", "api_request", "supabase_database"}:
                values.append({
                    "source_type": ntype,
                    "node_type": ntype,
                    "description": item.get("description", ""),
                    "config_fields": item.get("config_schema", []),
                })
        return values

