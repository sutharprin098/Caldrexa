# Copyright © 2026 Caldrexa. All rights reserved.
# Proprietary and confidential software.
# Unauthorized copying, modification, distribution, or commercial use is prohibited without written permission.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

import os
import copy
import re
import ast
import json
import hashlib
import logging
import urllib.parse
from typing import Dict, List, Any, Optional, Tuple

logger = logging.getLogger(__name__)

class InvalidBoundingBox(ValueError):
    """A user-supplied geographic bounding box is invalid."""

class InvalidAlertCondition(ValueError):
    """An alert comparison cannot be mapped to a known output metric."""

class InvalidWorkflowCondition(ValueError):
    """A requested conditional branch cannot be represented safely."""

class DynamicCompilerEngine:
    def __init__(self, gemini_api_key: Optional[str] = None):
        self.api_key = gemini_api_key

    @staticmethod
    def _node_count_warning(prompt: str, actual_count: int) -> Optional[str]:
        request = re.search(r"(?<![\d.\-])(?:(at least|at most|exactly)\s+)?(\d+)\s*[- ]?\s*nodes?\b", (prompt or "").lower())
        if not request:
            return None
        qualifier, requested = request.group(1), int(request.group(2))
        matches = actual_count >= requested if qualifier == "at least" else actual_count <= requested if qualifier == "at most" else actual_count == requested
        if matches:
            return None
        return f"Requested {qualifier + ' ' if qualifier else ''}{requested} nodes, but generated {actual_count}; the workflow may be incomplete."

    @staticmethod
    def _parse_alert_threshold(instruction: str, available_metrics: Optional[Any] = None) -> Optional[Dict[str, Any]]:
        """Parse explicit numeric alert comparisons without changing their inclusivity."""
        text = instruction.lower()
        comparisons = list(re.finditer(r"(>=|<=|>|<|\bat least\b|\bat most\b|\bgreater than\b|\bless than\b|\bbelow\b|\bunder\b|\babove\b|\bover\b|\bexceeds?\b)\s*(-?\d+(?:\.\d+)?)", text))
        if not comparisons:
            return None
        alert_word = re.search(r"\b(?:alert|warn|notify|notification)\b", text)
        after_alert = [match for match in comparisons if alert_word and match.start() > alert_word.start()]
        comparison = after_alert[0] if after_alert else comparisons[-1]
        raw_prefix = text[alert_word.end():comparison.start()] if after_alert else text[:comparison.start()]
        # Isolate the local metric phrase immediately preceding the operator (not the whole paragraph)
        local_clause = re.split(r"[,;.\n]|\b(?:and|then|with|where|when|if|while|filter|events|items|records|rows|features)\b", raw_prefix)[-1]
        metric_text = local_clause.strip() or raw_prefix.strip()
        def _metric_keys(value: Any, prefix: str = "") -> List[str]:
            keys: List[str] = []
            if isinstance(value, dict):
                for key, item in value.items():
                    path = f"{prefix}.{key}" if prefix else str(key)
                    if isinstance(item, (int, float)) and not isinstance(item, bool):
                        keys.append(path)
                    elif isinstance(item, str) and item.lower() in {"number", "integer", "float", "numeric", "int"}:
                        keys.append(path)
                    elif isinstance(item, dict) and str(item.get("type", "")).lower() in {"number", "integer", "float", "numeric", "int"}:
                        keys.append(path)
                    elif isinstance(item, (dict, list)):
                        keys.extend(_metric_keys(item, path))
            elif isinstance(value, list):
                for item in value[:10]:
                    if isinstance(item, str):
                        keys.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        if str(item.get("type", "number")).lower() in {"number", "integer", "float", "numeric", "int"}:
                            keys.append(str(item["name"]))
                    else:
                        keys.extend(_metric_keys(item, prefix))
            return keys
        candidates = _metric_keys(available_metrics)
        if not candidates:
            raise InvalidAlertCondition("Cannot verify the alert metric from the available output schema; provide a numeric output field name.")
        from difflib import SequenceMatcher
        wanted = re.sub(r"[^a-z0-9]+", " ", metric_text).strip()
        stop_metric_words = {"is", "are", "be", "the", "a", "an", "of", "in", "at", "for", "value", "level"}
        wanted_tokens = {t for t in wanted.split() if len(t) > 1 and t not in stop_metric_words}
        scored = []
        for key in candidates:
            label = re.sub(r"[^a-z0-9]+", " ", key.lower()).strip()
            label_tokens = {t for t in label.split() if len(t) > 1}
            score = SequenceMatcher(None, wanted, label).ratio() if wanted else 0.0
            if wanted and (wanted in label or label in wanted):
                score += 0.5
            elif wanted_tokens and label_tokens and (wanted_tokens & label_tokens):
                score += 0.45 * (len(wanted_tokens & label_tokens) / max(1, len(wanted_tokens)))
            scored.append((score, key))
        scored.sort(reverse=True)
        if not scored or scored[0][0] < 0.35:
            raise InvalidAlertCondition(f"Metric '{metric_text.strip()}' is not present in the available output schema: {', '.join(candidates[:12])}")
        metric = scored[0][1]
        operator = comparison.group(1)
        condition = {">=": "gte", "<=": "lte", ">": "gt", "<": "lt", "at least": "gte", "at most": "lte", "greater than": "gt", "less than": "lt", "below": "lt", "under": "lt", "above": "gt", "over": "gt", "exceed": "gt", "exceeds": "gt"}[operator]
        return {"condition": condition, "metric_key": metric, "threshold": float(comparison.group(2))}

    @staticmethod
    def _has_valid_run_function(code: str) -> bool:
        """Verify code compiles and top-level `def run(...)` contains a return statement."""
        try:
            tree = ast.parse(code)
            compile(tree, "<ai-generated-node>", "exec")
        except SyntaxError:
            return False
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "run":
                return any(isinstance(sub, ast.Return) for sub in ast.walk(node))
        return False

    def _select_data_source_and_bbox(self, prompt: str) -> Dict[str, Any]:
        """Validate any explicit numeric bbox in the prompt without hardcoded keyword/city guessing."""
        bbox = ""
        explicit_bbox_match = re.search(r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", prompt or "")
        if explicit_bbox_match:
            bvals = [float(explicit_bbox_match.group(i)) for i in range(1, 5)]
            if -180 <= bvals[0] <= 180 and -90 <= bvals[1] <= 90 and -180 <= bvals[2] <= 180 and -90 <= bvals[3] <= 90 and bvals[0] < bvals[2] and bvals[1] < bvals[3]:
                bbox = f"{bvals[0]},{bvals[1]},{bvals[2]},{bvals[3]}"
            else:
                raise InvalidBoundingBox("Invalid bounding box: expected west,south,east,north within longitude/latitude bounds, with west < east and south < north.")
        return {"source": "", "collection": "", "bbox": bbox}

    @staticmethod
    def _extract_local_files_and_bbox(text: str) -> Dict[str, Any]:
        """Extract local vector/raster file paths (including spaces) and compute WGS84 bbox."""
        raw_text = text or ""
        exts = r"(?:kmz|kml|geojson|json|shp|gpkg|tif|tiff|csv|xlsx|zip)"
        # Match Windows paths like D:\foo\bar baz.kmz or Unix paths /foo/bar.geojson
        win_matches = re.findall(rf"([A-Za-z]:\\[^\r\n\"'<>|]+?\.{exts})(?=\s|$|[\"'.,;)])", raw_text, flags=re.IGNORECASE)
        unix_matches = re.findall(rf"(?<![\w./\\:])(/(?:[^\s\"'<>|]+/)*[^\r\n\"'<>|]+?\.{exts})(?=\s|$|[\"'.,;)])", raw_text, flags=re.IGNORECASE)
        relative_matches = re.findall(rf"(?<![\w./\\:])((?:\.{{1,2}}/|[\w.-]+/)+[^\s\"'<>|]+?\.{exts})(?=\s|$|[\"'.,;)])", raw_text, flags=re.IGNORECASE)
        bare_matches = re.findall(rf"(?<![\w./\\:])([\w.-]+?\.{exts})(?=\s|$|[\"'.,;)])", raw_text, flags=re.IGNORECASE)
        quoted_matches = re.findall(rf"[\"']([^\"'\r\n]+?\.{exts})[\"']", raw_text, flags=re.IGNORECASE)
        paths: List[str] = []
        for p in win_matches + unix_matches + quoted_matches + relative_matches + bare_matches:
            clean = p.strip().strip("\"'")
            if clean and clean not in paths:
                paths.append(clean)

        bbox_str = ""
        for p in paths:
            if not os.path.exists(p):
                continue
            try:
                from core.nodes.pipeline_nodes import DataNode
                from core.nodes.base import ExecutionContext
                ctx = ExecutionContext(run_id="aoi_probe", job_id="aoi_probe", node_id="aoi_probe", work_dir=".")
                res = DataNode().run({}, {"adapter": "local", "file_path": p}, ctx)
                if res.status == "success":
                    d = res.outputs.get("data") or {}
                    rl = d.get("raster_layer") or {}
                    if isinstance(rl.get("bounds_4326"), list) and len(rl["bounds_4326"]) == 4:
                        b = rl["bounds_4326"]
                        bbox_str = f"{float(b[0]):.5f},{float(b[1]):.5f},{float(b[2]):.5f},{float(b[3]):.5f}"
                        break
                    fc = d.get("geojson") or {}
                    coords_all: List[List[float]] = []
                    def _walk_coords(obj: Any):
                        if isinstance(obj, list):
                            if len(obj) >= 2 and isinstance(obj[0], (int, float)) and isinstance(obj[1], (int, float)):
                                coords_all.append([float(obj[0]), float(obj[1])])
                            else:
                                for item in obj:
                                    _walk_coords(item)
                    for feat in fc.get("features", []) or []:
                        _walk_coords((feat.get("geometry") or {}).get("coordinates"))
                    if coords_all:
                        lons = [c[0] for c in coords_all]
                        lats = [c[1] for c in coords_all]
                        bbox_str = f"{min(lons):.5f},{min(lats):.5f},{max(lons):.5f},{max(lats):.5f}"
                        break
            except Exception as exc:
                logger.warning("Unable to inspect local data file %s: %s", p, exc)
                continue
        return {"paths": paths, "bbox": bbox_str}

    def _ai_modify_graph(self, nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], instruction: str) -> Optional[Dict[str, Any]]:
        """Use AI to apply structured n8n/Lovable-style edits to existing nodes & configs."""
        try:
            from core.ai_router import AIRouterClient
            client = AIRouterClient()
            if not client.is_configured():
                return None
            compact_nodes = [
                {
                    "id": n.get("id"),
                    "type": n.get("type") or n.get("data", {}).get("node_type"),
                    "title": n.get("data", {}).get("title"),
                    "config_keys": list((n.get("data", {}).get("config") or {}).keys()),
                    **(
                        {"current_code": str((n.get("data", {}).get("config") or {}).get("code") or "")[:2000]}
                        if (n.get("type") or n.get("data", {}).get("node_type")) in ("python_process", "custom_python")
                        else {}
                    ),
                }
                for n in nodes
            ]
            from core.ai_agent_loop import get_compact_node_catalog
            catalog = get_compact_node_catalog()
            sys_prompt = (
                "You are an AI workflow editor for Caldrexa. "
                "PREFER modifying existing nodes in-place (for example, updating `config_patch.code` inside an existing `python_process` node with a complete valid `def run(inputs, config, ctx):` function, or updating `bbox`, `prompt`, `threshold`, `schedule_interval`, `collection`) instead of adding redundant new nodes. "
                "Only add a new node if the user explicitly asks to add a new step/branch/alert.\n"
                "Given the current nodes and user instruction, output ONLY valid JSON (no markdown) with any applicable keys:\n"
                '{"updates": [{"node_id": "node_X", "title": "optional", "config_patch": {"key": "val"}}], '
                '"add_nodes": [{"type": "registered node type", "title": "short title", "config": {}, "after_node_id": "node_X", "source_port": "registered output port"}], '
                '"remove_node_ids": ["node_X"], '
                '"update_dashboard": "optional dashboard UI/layout/chart/theme instruction or empty string", '
                '"summary": "short summary of the change"}\n'
                f"Registered node catalog and schemas: {json.dumps(catalog, ensure_ascii=False)}"
            )
            raw = client.chat_completion(
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": f"Nodes: {json.dumps(compact_nodes)}\nInstruction: {instruction}"},
                ],
                max_tokens=4096,
                temperature=0.1,
            )
            from core.structured_ai import parse_json_document
            parsed = parse_json_document(raw)
            if not isinstance(parsed, dict):
                return None
            # Validate any AI-updated Python code before applying it
            for upd in (parsed.get("updates") or []):
                patch = upd.get("config_patch")
                if isinstance(patch, dict) and isinstance(patch.get("code"), str):
                    cleaned_code = re.sub(r"^```python\s*|\s*```$", "", patch["code"].strip(), flags=re.MULTILINE)
                    if self._has_valid_run_function(cleaned_code):
                        patch["code"] = cleaned_code
                    else:
                        patch.pop("code", None)
            return parsed
        except Exception as exc:
            logger.exception("AI graph modification failed: %s", exc)
            return None

    @staticmethod
    def _research_online_context(prompt: str) -> str:
        """Fetch lightweight live online context (location bbox + public API hints) before planning."""
        import urllib.parse as _uparse
        import urllib.request as _ureq

        notes: List[str] = []
        clean = re.sub(r"\s+", " ", str(prompt or "")).strip()
        if not clean:
            return ""
        # 1. Resolve place/city/airport bounding box via OpenStreetMap Nominatim
        # Skip geocoding when the prompt requests global/worldwide scope or matches technical/agency tokens.
        is_global_scope = bool(
            re.search(r"\b(global|globally|worldwide|across the world|entire world|planet-wide|all over the world)\b", clean, flags=re.IGNORECASE)
        )
        non_place_tokens = {
            "usgs", "nasa", "noaa", "ecmwf", "copernicus", "sentinel", "landsat", "modis", "viirs",
            "stac", "dem", "ndvi", "ndwi", "sam3", "global", "worldwide", "earth", "world",
            "utc", "json", "geojson", "python", "dashboard", "supabase", "openaq", "firms", "eonet",
        }
        place_match = None if is_global_scope else re.search(
            r"\b(?:in|at|over|near|for|around)\s+([A-Z][A-Za-z0-9\s\-]{2,45})",
            clean,
        )
        if place_match:
            place_q = place_match.group(1).strip(" .,;:")
            first_word = place_q.split()[0].lower().rstrip("-0123456789") if place_q.split() else ""
            if first_word in non_place_tokens or place_q.lower() in non_place_tokens:
                place_q = ""
        else:
            place_q = ""
        if place_q:
            try:
                url = f"https://nominatim.openstreetmap.org/search?q={_uparse.quote(place_q)}&format=json&limit=1"
                req = _ureq.Request(url, headers={"User-Agent": "Caldrexa/2.0 (geospatial-planner)"})
                with _ureq.urlopen(req, timeout=4) as resp:
                    items = json.loads(resp.read().decode("utf-8", errors="ignore"))
                if isinstance(items, list) and items:
                    bb = items[0].get("boundingbox")  # [south, north, west, east]
                    if isinstance(bb, list) and len(bb) == 4:
                        s, n, w, e = float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])
                        notes.append(f"Resolved '{place_q}' bbox: {w:.4f},{s:.4f},{e:.4f},{n:.4f} ({items[0].get('display_name', '')[:80]})")
            except Exception as exc:
                logger.warning("Location lookup failed for %s: %s", place_q, exc)

        # 2. Quick DuckDuckGo Instant Answer lookup for unfamiliar domain/API terms
        try:
            q = clean[:140]
            ddg_url = f"https://api.duckduckgo.com/?q={_uparse.quote(q)}&format=json&no_html=1&skip_disambig=1"
            req = _ureq.Request(ddg_url, headers={"User-Agent": "Caldrexa/2.0"})
            with _ureq.urlopen(req, timeout=4) as resp:
                ddg = json.loads(resp.read().decode("utf-8", errors="ignore"))
            abstract = str((ddg or {}).get("AbstractText") or "").strip()
            if abstract:
                notes.append(f"Web context: {abstract[:220]}")
        except Exception as exc:
            logger.warning("Online context lookup failed: %s", exc)
        return "\n".join(notes)

    def _ai_plan_open_request(self, prompt: str, research_context: str = "") -> Optional[Dict[str, Any]]:
        """Use AI to plan non-hardcoded locations, public APIs, and custom workflows."""
        try:
            from core.ai_router import AIRouterClient
            from core.ai_agent_loop import get_compact_node_catalog
            client = AIRouterClient()
            if not client.is_configured():
                return None
            catalog_hint = json.dumps(
                [{"node_type": c["node_type"], "inputs": c["inputs"], "outputs": c["outputs"], "fields": [f["name"] for f in c["config_fields"]]} for c in get_compact_node_catalog()]
            )
            from core.data_source_registry import DataSourceRegistry
            datasets_hint = json.dumps(DataSourceRegistry().discover(), ensure_ascii=False)
            sys_prompt = (
                "You are an autonomous workflow planner for Caldrexa. Given a user request, output ONLY valid JSON (no markdown) with keys:\n"
                '{"title": "short 3-6 word title", "location_name": "city or Global", '
                '"requires_location": false, "bbox": "min_lon,min_lat,max_lon,max_lat", '
                '"needs_trigger": false, "trigger": {"mode": "schedule|webhook|file_watch", "schedule_interval": "every_5_min|every_15_min|every_1_hour|daily_at_time", "run_at_time": ""}, '
                '"source_type": "registered adapter type or http_api", '
                '"sources": [{"source_type": "...", "collection": "...", "label": "...", "bbox": "...", "download_assets": true, "asset_key": "...", "asset_keys": "", "required_asset_keys": "", "clip_to_bbox": true}], '
                '"python_title": "short 2-4 word analysis node title", '
                '"analysis_steps": ["normalize", "spatial_join", "aggregate", "rank"], '
                '"api_url": "verified no-auth HTTPS JSON API URL if source_type is http_api else empty string", '
                '"api_label": "short node title", '
                '"chart_type": "bar|line|doughnut|pie", '
                '"theme": "light_clean|dark_ops|navy_pro|amber_tactical|emerald_forest", '
                '"needs_python": true, "needs_dashboard": true, "needs_sam3": false, '
                '"sam3_target": "", "needs_alert": false, "alert_metric_key": "", "output_schema": {"numeric_metrics": []}, "needs_local_storage": false, '
                '"needs_supabase": false, "needs_publish": false}\n'
                f"Registered Node Catalog Schemas: {catalog_hint}\n"
                f"Available Data Sources & Collections: {datasets_hint}\n"
                "Plan the complete workflow from the user's true intent:\n"
                "- Set `needs_trigger=false` for one-time/manual requests. Create a trigger only for an explicit schedule, webhook/event, file watch, or recurring polling request. Never emit a placeholder manual trigger.\n"
                "- When the request implies multiple datasets, return every relevant source in `sources` with accurate `bbox` and `collection`.\n"
                "- Set `needs_sam3=true` ONLY when the user explicitly asks for visual object detection/segmentation on satellite or aerial imagery (e.g., counting parked planes or ships in imagery), and set `sam3_target` to the object prompt.\n"
                "- Check `spatial_mode` on the selected data source: when `spatial_mode` is `global_or_bbox` or `none` and the user asks for global/worldwide data or does not name a specific region, set `requires_location=false`, `bbox=\"\"`, and choose a global collection (such as `default_collection`), NEVER `bbox_query` or a fake whole-world bbox.\n"
                "- Select only a discovered/verified adapter or an explicit HTTPS API. Treat collection, asset keys, and output fields as dynamic metadata returned by that source; never guess them. For an API not present in the registered catalog, research its documentation, verify the endpoint with a real probe, and return the user-supplied or verified URL. Never guess a URL."
            )
            user_msg = f"{prompt}\n\nOnline research:\n{research_context}" if research_context else prompt
            raw = client.chat_completion(
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
                max_tokens=max(1800, min(12000, 1200 + len(catalog_hint) // 2 + len(datasets_hint) // 2 + len(prompt) // 3)),
                temperature=0.1,
            )
            from core.structured_ai import parse_json_document
            plan = parse_json_document(raw)
            if not isinstance(plan, dict):
                return None
            if plan.get("source_type") == "http_api" and plan.get("api_url"):
                import urllib.request as _ureq
                try:
                    req = _ureq.Request(str(plan["api_url"]), headers={"User-Agent": "Caldrexa/2.0"})
                    with _ureq.urlopen(req, timeout=5) as resp:
                        if getattr(resp, "status", 200) >= 400:
                            return None
                except Exception as exc:
                    logger.warning("Planned API endpoint probe failed: %s", exc)
                    return None
            return plan
        except Exception as exc:
            logger.exception("AI open-request planning failed: %s", exc)
            return None

    @staticmethod
    def _extract_explicit_api_urls(prompt: str) -> List[str]:
        """Return user-supplied API endpoints, without inventing URLs.

        A URL is promoted to an API node only when the request clearly asks
        for an API/REST/webhook integration. Ordinary location links should
        not silently become network calls.
        """
        text = prompt or ""
        low = text.lower()
        if not any(token in low for token in ("api", "rest", "webhook", "endpoint", "http request", "http api")):
            return []
        urls = re.findall(r"https?://[^\s'\"<>()[\]]+", text, flags=re.IGNORECASE)
        out: List[str] = []
        for raw in urls:
            url = raw.rstrip(".,;:)")
            parsed = urllib.parse.urlparse(url)
            if parsed.scheme in {"http", "https"} and parsed.hostname and url not in out:
                out.append(url)
        return out[:8]

    @staticmethod
    def _protect_api_url(url: str) -> str:
        """Move credential-like query values into the encrypted vault."""
        parsed = urllib.parse.urlsplit(url)
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        sensitive = {"key", "api_key", "apikey", "token", "access_token", "secret", "password", "signature", "sig"}
        protected = []
        for key, value in pairs:
            if key.lower() in sensitive and value and not value.startswith("{{"):
                secret_name = "API_URL_" + hashlib.sha256(f"{key}={value}".encode("utf-8")).hexdigest()[:12].upper()
                try:
                    from core.secrets_vault import set_secret
                    set_secret(secret_name, value)
                    value = "{{" + secret_name + "}}"
                except Exception as exc:
                    # Do not persist a plaintext credential if the vault is
                    # unavailable; the resulting node reports its real error.
                    logger.warning("Could not move URL credential into vault: %s", exc)
                    value = ""
            protected.append((key, value))
        encoded_query = "&".join(
            urllib.parse.quote(str(key), safe="") + "=" + (
                value if str(value).startswith("{{") and str(value).endswith("}}")
                else urllib.parse.quote(str(value), safe="")
            )
            for key, value in protected
        )
        return urllib.parse.urlunsplit(parsed._replace(query=encoded_query))

    def sanitize_prompt_for_storage(self, prompt: str) -> str:
        safe_prompt = (prompt or "").strip()
        for raw_url in self._extract_explicit_api_urls(safe_prompt):
            safe_prompt = safe_prompt.replace(raw_url, self._protect_api_url(raw_url))
        return safe_prompt

    def _generate_supabase_sql(self, prompt: str) -> str:
        """Ask the configured AI router for executable PostgreSQL SQL for Supabase."""
        fallback = "create table if not exists public.caldrexa_workflow_records (id bigint generated by default as identity primary key, run_id text, payload jsonb not null, created_at timestamptz not null default now());"
        try:
            from core.ai_router import AIRouterClient
            client = AIRouterClient()
            if client.is_configured():
                reply = client.chat_completion([
                    {"role": "system", "content": "Write only executable PostgreSQL SQL for Supabase. No markdown, no explanation, no fake data. Use public schema unless the user specifies another schema."},
                    {"role": "user", "content": prompt},
                ], max_tokens=2048, temperature=0.1)
                sql = re.sub(r"^```(?:sql|postgresql)?\s*|\s*```$", "", str(reply or "").strip(), flags=re.IGNORECASE | re.DOTALL).strip()
                if sql and re.match(r"^(select|with|insert|update|delete|create|alter|drop|grant|revoke)\b", sql, flags=re.IGNORECASE):
                    return sql
        except Exception as exc:
            logger.warning("Supabase SQL synthesis unavailable; using validated fallback: %s", exc)
        return fallback

    @staticmethod
    def _native_agent_enabled() -> bool:
        """Whether the configured model should own graph construction."""
        if os.environ.get("CALDREXA_DISABLE_NATIVE_AGENT", "").strip().lower() in {"1", "true", "yes"}:
            return False
        try:
            from core.ai_router import AIRouterClient
            return AIRouterClient().is_configured()
        except Exception as exc:
            logger.warning("Unable to inspect AI provider configuration: %s", exc)
            return False

    def _synthesize_with_native_agent(self, prompt: str, progress_cb: Optional[Any] = None) -> Dict[str, Any]:
        """Build a complete graph from the registry-backed agent contract.

        No domain template is applied here. The model selects registered node
        types and configurations; the agent validates the resulting graph
        before it reaches the editor or queue.
        """
        from core.autonomous_agent import AutonomousWorkflowAgent
        from core.ai_workflow_planner import build_execution_plan
        from core.dashboard_synthesizer import next_project_id, synthesize_project_dashboard

        if progress_cb:
            progress_cb("agent_plan", "Planning with registered capabilities", "in_progress", "")
        agent = AutonomousWorkflowAgent()
        plan = agent.plan(prompt, {"surface": "workflow_synthesis", "language": "auto"})
        nodes = plan["nodes"]
        edges = plan["edges"]
        project_id = next_project_id()
        dashboard_url = None
        title = str(plan.get("title") or plan.get("intent") or "Caldrexa Workflow")[:120]
        for node in nodes:
            node_type = node.get("type") or node.get("data", {}).get("node_type")
            cfg = node.setdefault("data", {}).setdefault("config", {})
            if node_type != "output":
                continue
            out_mode = str(cfg.get("output_mode") or "dashboard")
            cfg["project_id"] = project_id
            node.setdefault("parameters", {}).update(cfg)
            if out_mode not in {"dashboard", "dashboard_and_alert"}:
                continue
            cfg.setdefault("title", title)
            node.setdefault("parameters", {}).update(cfg)
            dashboard_url = f"/{cfg['project_id']}/dashboard"
            try:
                synthesize_project_dashboard(
                    project_id=str(cfg["project_id"]),
                    title=str(cfg.get("title") or title),
                    prompt=prompt,
                    flow={"nodes": nodes, "edges": edges},
                    use_llm=True,
                )
            except Exception as exc:
                plan.setdefault("warnings", []).append(f"Dashboard generation failed: {exc}")
            break
        execution_plan = build_execution_plan(nodes, edges, prompt=prompt, mode="ai")
        if execution_plan.get("status") == "blocked":
            raise RuntimeError("Agent generated a workflow that cannot execute: " + "; ".join(execution_plan.get("warnings", [])))
        if progress_cb:
            progress_cb("agent_plan", "Planning with registered capabilities", "done", f"{len(nodes)} nodes")
        return {
            "status": "success",
            "project_id": project_id,
            "dashboard_url": dashboard_url,
            "flow_title": title,
            "prompt": prompt,
            "nodes": nodes,
            "edges": edges,
            "execution_plan": execution_plan,
            "summary": plan.get("explanation") or "Built and validated a registry-backed workflow.",
            "agent_plan_id": plan.get("plan_id"),
        }

    def synthesize_flow(self, user_prompt: str, progress_cb: Optional[Any] = None) -> Dict[str, Any]:
        def _emit(step_id: str, label: str, status: str, detail: str = "") -> None:
            if progress_cb:
                try:
                    progress_cb(step_id, label, status, detail)
                except Exception as exc:
                    logger.debug("Progress callback failed for %s: %s", step_id, exc)

        _emit("extract_aoi", "Extracting AOI, data source & parameters", "in_progress")
        prompt = self.sanitize_prompt_for_storage(user_prompt)
        explicit_bbox_match = re.search(r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", prompt or "")
        explicit_bbox_in_prompt = bool(explicit_bbox_match)
        explicit_bbox = ""
        if explicit_bbox_match:
            bvals = [float(explicit_bbox_match.group(i)) for i in range(1, 5)]
            if -180 <= bvals[0] <= 180 and -90 <= bvals[1] <= 90 and -180 <= bvals[2] <= 180 and -90 <= bvals[3] <= 90 and bvals[0] < bvals[2] and bvals[1] < bvals[3]:
                explicit_bbox = f"{bvals[0]},{bvals[1]},{bvals[2]},{bvals[3]}"
            else:
                raise InvalidBoundingBox("Invalid bounding box: expected west,south,east,north within longitude/latitude bounds, with west < east and south < north.")
        if self._native_agent_enabled():
            return self._synthesize_with_native_agent(prompt, progress_cb=progress_cb)
        # Validate any explicit numeric bbox from the prompt; source/collection
        # selection is driven 100% by the AI planner below.
        local_info = self._extract_local_files_and_bbox(prompt)
        explicit_api_urls = self._extract_explicit_api_urls(prompt)

        research_ctx = ""
        research_place = ""
        research_bbox = ""
        if not explicit_bbox_in_prompt and not local_info["bbox"]:
            _emit("research_online", "Researching best APIs & location online", "in_progress")
            research_ctx = self._research_online_context(prompt)
            _emit("research_online", "Researching best APIs & location online", "done")
            res_match = re.search(r"Resolved '([^']+)' bbox:\s*(-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?)", research_ctx or "")
            if res_match:
                research_place = res_match.group(1).strip()
                research_bbox = res_match.group(2).strip()

        _emit("plan_workflow", "Planning workflow architecture", "in_progress")
        ai_plan = self._ai_plan_open_request(prompt, research_context=research_ctx)
        if ai_plan is None:
            ai_plan = self._ai_plan_open_request(prompt, research_context=research_ctx)
        _emit("plan_workflow", "Planning workflow architecture", "done")
        boundary_request = re.search(r"(?:add|create|show|display|lagao|jodo|banao)\s+(?P<place>.+?)\s+(?:boundary|border|polygon|सीमा)", prompt or "", re.I) or re.search(r"(?P<place>[A-Za-z][A-Za-z .'-]{2,})\s+(?:boundary|border|polygon)", prompt or "", re.I)
        if not ai_plan and boundary_request:
            place = re.sub(r"\s+(?:ki|ka|ke|kī|kā|ke)\s*$", "", boundary_request.group("place"), flags=re.I).strip(" ,.!?")
            ai_plan = {
                "title": f"Boundary • {place}", "location_name": place, "bbox": "",
                "requires_location": False, "source_type": "openstreetmap", "collection": "boundary",
                "sources": [{"source_type": "openstreetmap", "collection": "boundary", "label": f"Boundary • {place}", "bbox": ""}],
                "needs_trigger": False, "needs_python": False, "needs_dashboard": True,
            }
        if not ai_plan and (explicit_api_urls or local_info.get("paths")):
            # Safe schema fallback for provider outages: only build around
            # inputs the user explicitly supplied or a file verified locally.
            ai_plan = {
                "title": "Explicit Input Workflow",
                "location_name": "",
                "requires_location": bool(local_info.get("paths")),
                "bbox": local_info.get("bbox", ""),
                "source_type": "local_files" if local_info.get("paths") else "http_api",
                "sources": [],
                "needs_trigger": False,
                "needs_python": False,
                "needs_dashboard": any(w in (prompt or "").lower() for w in ("dashboard", "map", "chart", "visualiz")),
            }
        if not ai_plan:
            raise RuntimeError("AI workflow planner is unavailable and no explicit, verifiable input was supplied for deterministic fallback.")

        planned_src = str(ai_plan.get("source_type") or "").strip()
        if not planned_src:
            raise RuntimeError("AI planner did not select a verified data source")
        planned_col = str(ai_plan.get("collection") or "").strip()
        from core.data_source_registry import DataSourceRegistry, parse_and_validate_bbox, is_global_extent_bbox
        ds_reg = DataSourceRegistry()
        base_cap_info = ds_reg.get_capability(planned_src, "")
        cap_info = ds_reg.get_capability(planned_src, planned_col)
        base_spatial_mode = str((base_cap_info or {}).get("spatial_mode") or "")
        cap_spatial_mode = str((cap_info or {}).get("spatial_mode") or "")

        planned_bbox_raw = str(ai_plan.get("bbox") or "").strip()
        parsed_planned_bbox: Optional[List[float]] = None
        try:
            parsed_planned_bbox = parse_and_validate_bbox(planned_bbox_raw)
        except ValueError:
            parsed_planned_bbox = None
        if base_spatial_mode in {"global_or_bbox", "none"} and is_global_extent_bbox(parsed_planned_bbox):
            parsed_planned_bbox = None

        if explicit_bbox:
            resolved_bbox = explicit_bbox
        elif local_info["bbox"]:
            resolved_bbox = local_info["bbox"]
        elif parsed_planned_bbox is not None:
            resolved_bbox = ",".join(str(x) for x in parsed_planned_bbox)
        elif research_bbox:
            resolved_bbox = research_bbox
        elif (
            cap_spatial_mode in {"global_or_bbox", "none", "place_or_bbox"}
            or base_spatial_mode in {"global_or_bbox", "none", "place_or_bbox"}
            or planned_src in {"local_files", "http_api", "api", "database"}
            or not bool(ai_plan.get("requires_location"))
        ):
            resolved_bbox = ""
        else:
            raise InvalidBoundingBox("No verified analysis area was returned. Provide a city, coordinates, boundary file, or bounding box.")

        # Ensure global/unbounded queries on global_or_bbox providers resolve to a valid global collection
        ds_norm = ds_reg.validate_config({"adapter": "catalog", "source": planned_src, "collection": planned_col, "bbox": resolved_bbox}, strict_runtime=False)
        if ds_norm.get("collection"):
            planned_col = str(ds_norm["collection"])

        sel = {
            "source": planned_src,
            "collection": planned_col,
            "bbox": resolved_bbox,
        }
        title = ai_plan.get("title") or self._generate_project_title(prompt)
        _emit("extract_aoi", "Extracting AOI, data source & parameters", "done", f"{sel['source']} ({sel['bbox']})")

        from core.nodes.pipeline_nodes import DEFAULT_PYTHON_CODE
        from core.dashboard_synthesizer import next_project_id, get_project_dir, synthesize_project_dashboard

        project_id = next_project_id()

        if not explicit_api_urls and str(ai_plan.get("source_type") or "").strip() == "http_api":
            planned_api = str(ai_plan.get("api_url") or "").strip()
            if planned_api.startswith("https://") and urllib.parse.urlparse(planned_api).hostname:
                explicit_api_urls = [planned_api]

        wants_combine = bool(ai_plan.get("needs_combine")) or len(ai_plan.get("sources") or []) > 1
        want_local_storage = bool(ai_plan.get("needs_local_storage"))
        want_supabase = bool(ai_plan.get("needs_supabase"))
        want_publish = bool(ai_plan.get("needs_publish"))
        want_alert = bool(ai_plan.get("needs_alert"))
        want_dashboard = want_publish or bool(ai_plan.get("needs_dashboard", True))
        want_python = bool(ai_plan.get("needs_python", True)) or wants_combine
        mcdm_request = bool(ai_plan.get("needs_mcdm"))

        py_code = DEFAULT_PYTHON_CODE
        if want_python:
            _emit("synthesize_python", "Synthesizing Python analysis logic", "in_progress")
            try:
                from core.ai_router import AIRouterClient
                client = AIRouterClient()
                if client.is_configured():
                    loc_hint = research_place or ai_plan.get("location_name") or "auto"
                    sys_prompt = (
                        "Write ONLY valid, complete Python code defining `def run(inputs, config, ctx):` for Caldrexa. "
                        "Use ONLY Python standard library (`json`, `math`, `statistics`, `datetime`, `collections`, `re`) so it runs reliably in any sandbox.\n"
                        "Read `data = inputs.get('data') or inputs.get('result') or {}`. Handle both upstream GeoJSON `FeatureCollection` (from `inputs['data']['geojson']` or `inputs['data']`) and raw JSON dicts/lists cleanly. Never invent or fabricate synthetic data when input is empty; return an explicit empty state or error.\n"
                        "Always compute:\n"
                        "1. `fc`: a valid GeoJSON `FeatureCollection` with `Point` or `Polygon` features and informative `properties`.\n"
                        "2. `chart`: `{'label': '...', 'labels': [...], 'values': [...]}` (non-empty numeric values).\n"
                        "3. `table`: list of flat dicts (max 25 rows) summarizing the features/records.\n"
                        "4. `metrics`: dict of scalar KPIs (int/float/str).\n"
                        "Return exactly:\n"
                        "`{'outputs': {'result': {'geojson': fc, 'chart': chart, 'table': table, 'metrics': metrics}}, 'preview': {'type': 'geojson', 'geojson': fc}, 'metrics': metrics, 'summary': '...'}`.\n"
                        "No markdown explanations; output ONLY Python code."
                    )
                    user_ctx = (
                        f"Request: {prompt}\n"
                        f"Context -> Location: {loc_hint}, BBox: {sel['bbox']}, Upstream source: {sel['source']} ({sel['collection']})."
                    )
                    messages = [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_ctx}]
                    for attempt in range(2):
                        llm_code = client.chat_completion(messages, max_tokens=4096, temperature=0.15 if attempt == 0 else 0.05)
                        if "def run(" not in (llm_code or ""):
                            break
                        cleaned = re.sub(r"^```python\s*|\s*```$", "", llm_code.strip(), flags=re.MULTILINE)
                        if self._has_valid_run_function(cleaned):
                            py_code = cleaned
                            break
                        messages.append({"role": "assistant", "content": llm_code})
                        messages.append({"role": "user", "content": "Your previous code was incomplete or failed syntax/return validation. Output the complete, valid Python file ending with the `return {...}` inside `def run(inputs, config, ctx):`."})
            except Exception as exc:
                logger.warning("AI Python synthesis failed; using validated fallback code: %s", exc)
            _emit("synthesize_python", "Synthesizing Python analysis logic", "done")
        _emit("build_graph", "Building workflow nodes & connections", "in_progress")
        supabase_sql = self._generate_supabase_sql(prompt) if want_supabase else ""
        nodes: List[Dict[str, Any]] = []
        edges: List[Dict[str, Any]] = []
        x_pos = 80

        def _add_node(nid: str, ntype: str, title_str: str, cat: str, wtag: str, icon_name: str, cfg: Dict[str, Any], y_pos: int = 180, extra: Optional[Dict[str, Any]] = None):
            nonlocal x_pos
            d = {
                "title": title_str,
                "node_type": ntype,
                "category": cat,
                "worker_tag": wtag,
                "icon": icon_name,
                "config": cfg,
            }
            if extra:
                d.update(extra)
            nodes.append({"id": nid, "type": ntype, "position": {"x": x_pos, "y": y_pos}, "data": d})
            x_pos += 240

        ai_trig = ai_plan.get("trigger") if isinstance(ai_plan.get("trigger"), dict) else {}
        trig_mode = str(ai_trig.get("mode") or "").strip().lower()
        # New plans use needs_trigger explicitly. A legacy imported plan that
        # contains only an explicit trigger object remains backward-compatible;
        # no newly generated plan emits that placeholder object.
        legacy_explicit_trigger = "needs_trigger" not in ai_plan and bool(ai_trig)
        needs_trigger = bool(ai_plan.get("needs_trigger")) or trig_mode in {"schedule", "webhook", "file_watch"} or legacy_explicit_trigger
        trigger_id: Optional[str] = None
        if needs_trigger:
            trig_interval = str(ai_trig.get("schedule_interval") or "every_5_min").strip()
            trig_cfg: Dict[str, Any] = {"mode": trig_mode or "schedule", "schedule_interval": trig_interval, "bbox": sel["bbox"]}
            if ai_trig.get("run_at_time"):
                trig_cfg["run_at_time"] = str(ai_trig["run_at_time"]).strip()
            trig_title = f"{(trig_mode or 'schedule').replace('_', ' ').title()} Trigger ({trig_interval})"
            trigger_id = "node_trigger"
            _add_node(trigger_id, "trigger", trig_title, "input", "default", "zap", trig_cfg)

        # Detect data feeds from local files and AI-planned sources only.
        extra_sources: List[Dict[str, Any]] = []
        for local_path in local_info["paths"]:
            extra_sources.append({"source": "local_files", "collection": "local", "label": f"Local Data • {os.path.basename(local_path)}", "file_path": local_path})

        planned_sources = ai_plan.get("sources") if isinstance(ai_plan, dict) else None
        if isinstance(planned_sources, list):
            for planned in planned_sources[:8]:
                if not isinstance(planned, dict):
                    continue
                planned_type = str(planned.get("source_type") or planned.get("source") or "").strip()
                if not planned_type:
                    continue
                if planned_type == "http_api" and explicit_api_urls:
                    # Explicit API URLs are represented by api_request nodes,
                    # not by the geospatial data-source adapter.
                    continue
                planned_src_bbox = str(planned.get("bbox") or "").strip()
                if not re.fullmatch(r"-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?", planned_src_bbox):
                    planned_src_bbox = sel["bbox"]
                extra_sources.append({
                    "source": planned_type,
                    "collection": str(planned.get("collection") or "").strip()[:80],
                    "label": str(planned.get("label") or planned_type.replace("_", " ").title()).strip()[:80],
                    "bbox": planned_src_bbox,
                    "download_assets": planned.get("download_assets"),
                    "asset_key": str(planned.get("asset_key") or "").strip(),
                    "asset_keys": str(planned.get("asset_keys") or "").strip(),
                    "required_asset_keys": str(planned.get("required_asset_keys") or "").strip(),
                    "clip_to_bbox": planned.get("clip_to_bbox", True),
                })
        if not extra_sources and not explicit_api_urls and sel["source"]:
            extra_sources.append({"source": sel["source"], "collection": sel["collection"], "label": f"Data ({sel['source']})", "bbox": sel["bbox"], "clip_to_bbox": True})

        seen_src = set()
        unique_sources = []
        for s_item in extra_sources:
            source_key = (s_item["source"], s_item.get("collection", ""), s_item.get("file_path", ""))
            if source_key not in seen_src:
                seen_src.add(source_key)
                unique_sources.append(s_item)

        data_node_ids = []
        data_node_ports: Dict[str, str] = {}
        base_data_x = x_pos
        resolved_place = str(ai_plan.get("location_name") or research_place or "").strip()
        for idx, s_item in enumerate(unique_sources):
            nid = f"node_2_{idx+1}" if idx > 0 else "node_2"
            y_off = 180 if len(unique_sources) == 1 else (70 + idx * 170)
            if s_item["source"] == "local_files" and s_item.get("file_path"):
                nodes.append({"id": nid, "type": "data", "position": {"x": base_data_x, "y": y_off},
                              "data": {"title": s_item["label"], "node_type": "data", "category": "data",
                                       "worker_tag": "gis", "icon": "hard-drive",
                                       "config": {"adapter": "local", "file_path": s_item["file_path"], "data_type": "auto"}}})
                if trigger_id:
                    edges.append({"id": f"edge_{trigger_id}_{nid}", "source": trigger_id, "target": nid, "sourceHandle": "event", "targetHandle": "event"})
                data_node_ids.append(nid)
                data_node_ports[nid] = "data"
                continue
            source_bbox = sel["bbox"] if explicit_bbox_in_prompt else str(s_item.get("bbox") or sel["bbox"])
            dl_assets = s_item.get("download_assets")
            if dl_assets is None:
                dl_assets = False
            node_cfg: Dict[str, Any] = {
                "adapter": "catalog",
                "source": s_item["source"],
                "bbox": source_bbox,
                "place_name": resolved_place,
                "collection": s_item["collection"],
                "limit": 100 if s_item.get("source") == "openstreetmap" else 20,
                "download_assets": bool(dl_assets),
                "clip_to_bbox": bool(s_item.get("clip_to_bbox", True)),
                "max_downloads": "all",
            }
            if s_item.get("asset_key"):
                node_cfg["asset_key"] = s_item["asset_key"]
            if s_item.get("asset_keys"):
                node_cfg["asset_keys"] = s_item["asset_keys"]
            if s_item.get("required_asset_keys"):
                node_cfg["required_asset_keys"] = s_item["required_asset_keys"]
            nodes.append({
                "id": nid,
                "type": "data",
                "position": {"x": base_data_x, "y": y_off},
                "data": {
                    "title": s_item["label"],
                    "node_type": "data",
                    "category": "data",
                    "worker_tag": "gis",
                    "icon": "database",
                    "config": node_cfg,
                },
            })
            if trigger_id:
                edges.append({"id": f"edge_{trigger_id}_{nid}", "source": trigger_id, "target": nid, "sourceHandle": "event", "targetHandle": "event"})
            data_node_ids.append(nid)
            data_node_ports[nid] = "data"

        for idx, api_url in enumerate(explicit_api_urls, start=1):
            api_url = self._protect_api_url(api_url)
            parsed_url = urllib.parse.urlparse(api_url)
            host = parsed_url.hostname or "external-api"
            nid = f"node_api_{idx}"
            nodes.append({
                "id": nid,
                "type": "data",
                "position": {"x": base_data_x, "y": 70 + ((len(unique_sources) + idx - 1) * 170)},
                "data": {
                    "title": f"API • {host}",
                    "node_type": "data",
                    "category": "data",
                    "worker_tag": "default",
                    "icon": "globe",
                    "config": {
                        "adapter": "api",
                        "method": "GET",
                        "url": api_url,
                        "headers_json": "{}",
                        "body_json": "",
                        "query_params_json": "{}",
                        "secret_name": "",
                        "secret_auth": "none",
                        "secret_header": "X-API-Key",
                        "response_path": "",
                        "timeout_seconds": 25,
                        "max_response_bytes": 10485760,
                        "retries": 2,
                    },
                },
            })
            if trigger_id:
                edges.append({"id": f"edge_{trigger_id}_{nid}", "source": trigger_id, "target": nid, "sourceHandle": "event", "targetHandle": "event"})
            data_node_ids.append(nid)
            data_node_ports[nid] = "data"
        x_pos = base_data_x + 250
        if not data_node_ids:
            raise RuntimeError("The plan produced no executable input node; provide a verified source or explicit API URL.")
        last_id, last_port = data_node_ids[0], data_node_ports.get(data_node_ids[0], "data")

        if want_local_storage:
            _add_node("node_3", "storage", "Local Storage", "storage", "default", "hard-drive", {"backend": "local", "collection": sel["source"], "skip_if_duplicate": False})
            for d_id in data_node_ids:
                edges.append({"id": f"edge_{d_id}_node_3", "source": d_id, "target": "node_3", "sourceHandle": data_node_ports.get(d_id, "data"), "targetHandle": "data"})
            last_id, last_port = "node_3", "data"

        next_processing_node = 4 if want_local_storage else 3
        if want_python:
            py_title = str(ai_plan.get("python_title") or "Geospatial & AI Processing").strip()[:60]
            python_config: Dict[str, Any] = {"engine": "python", "code": py_code}
            if mcdm_request and isinstance(ai_plan.get("mcdm_criteria"), dict):
                python_config.update({"analysis": "mcdm", "project_id": project_id, "criteria": ai_plan["mcdm_criteria"]})
            elif len(unique_sources) > 1 or wants_combine:
                python_config.update({"analysis": "multi_source", "project_id": project_id, "source_count": len(unique_sources)})
            python_id = f"node_{next_processing_node}"
            _add_node(python_id, "processing", py_title, "process", "default", "cpu", python_config, extra={"generated_code": py_code})
            if not want_local_storage:
                for d_id in data_node_ids:
                    edges.append({"id": f"edge_{d_id}_{python_id}", "source": d_id, "target": python_id, "sourceHandle": data_node_ports.get(d_id, "data"), "targetHandle": "data"})
            else:
                edges.append({"id": f"edge_{last_id}_{python_id}", "source": last_id, "target": python_id, "sourceHandle": last_port, "targetHandle": "data"})
            last_id, last_port = python_id, "result"
            next_processing_node += 1

        if bool(ai_plan.get("needs_sam3")) and str(ai_plan.get("sam3_target") or "").strip():
            sam_id = f"node_{next_processing_node}"
            _add_node(
                sam_id,
                "processing",
                f"Vision Model • {str(ai_plan['sam3_target']).strip()[:28]}",
                "process",
                "default",
                "cpu",
                {
                    "engine": "external_model",
                    "model_provider": "replicate",
                    "prompt": str(ai_plan["sam3_target"]).strip(),
                    "threshold": 0.5,
                },
            )
            edges.append({"id": f"edge_{last_id}_{sam_id}", "source": last_id, "target": sam_id, "sourceHandle": last_port, "targetHandle": "data"})
            last_id, last_port = sam_id, "result"
            next_processing_node += 1

        p_low = prompt.lower()
        p_no_urls = re.sub(r"https?://\S+", " ", p_low)
        want_condition = bool(re.search(r"\b(if|else|condition|route)\b", p_no_urls)) and bool(
            re.search(r"(?:>=|<=|>|<|\bexceed\b|\babove\b|\bbelow\b|\balert\b)", p_no_urls)
        )
        want_ai_node = bool(re.search(r"\b(summarize|summary|ai prompt|llm|classify|advisory|draft reply|analyze with ai|ai agent)\b", p_no_urls))

        cond_id = None
        if want_condition:
            cond_id = f"node_{next_processing_node}"
            condition_start = re.search(r"\b(?:if|condition|filter|route)\b", p_low)
            condition_text = p_low[condition_start.start():] if condition_start else ""
            condition_text = re.split(r"\b(?:then|alert|notify|otherwise|else)\b|[;]", condition_text, maxsplit=1)[0]
            try:
                comparison = self._parse_alert_threshold(condition_text, ai_plan.get("output_schema") or ai_plan.get("metrics_schema"))
            except InvalidAlertCondition as exc:
                raise InvalidWorkflowCondition(str(exc)) from exc
            if comparison:
                operator = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[comparison["condition"]]
                metric_key = repr(comparison["metric_key"])
                cond_expr = f"float(metrics[{metric_key}]) {operator} {comparison['threshold']!r}"
            elif re.search(r"\b(?:any|non[- ]?empty)\b", condition_text):
                cond_expr = "bool(metrics)"
            else:
                raise InvalidWorkflowCondition("Cannot determine the requested branch condition; specify a metric and numeric comparison.")
            _add_node(cond_id, "logic", "Condition (If)", "control", "default", "git-branch", {"operation": "condition", "preset": "Custom expression", "expression": cond_expr})
            edges.append({"id": f"edge_{last_id}_{cond_id}", "source": last_id, "target": cond_id, "sourceHandle": last_port, "targetHandle": "data"})
            last_id, last_port = cond_id, "true_out"
            next_processing_node += 1

        if want_ai_node:
            ai_id = f"node_{next_processing_node}"
            _add_node(
                ai_id,
                "processing",
                "AI / LLM Reasoning",
                "process",
                "default",
                "cpu",
                {
                    "engine": "ai_llm",
                    "output_mode": "text",
                    "system_prompt": "You are Caldrexa AI Analyst. Summarize key findings and recommended actions concisely.",
                    "user_prompt": f"User goal: {prompt}\n\nData:\n{{{{input}}}}",
                },
                y_pos=300 if cond_id else 180,
            )
            ai_src_port = "false_out" if (cond_id and "else" in p_low) else last_port
            ai_src_id = cond_id if (cond_id and "else" in p_low) else last_id
            edges.append({"id": f"edge_{ai_src_id}_{ai_id}", "source": ai_src_id, "target": ai_id, "sourceHandle": ai_src_port, "targetHandle": "data"})
            if not (cond_id and "else" in p_low):
                last_id, last_port = ai_id, "result"
            next_processing_node += 1

        next_cloud_node = next_processing_node
        if want_supabase:
            supabase_id = f"node_{next_cloud_node}"
            _add_node(supabase_id, "storage", "Database Storage (Supabase)", "storage", "default", "hard-drive", {
                "backend": "database",
                "db_provider": "supabase",
                "supabase_access_token": "",
                "supabase_project_ref": "",
                "sql": supabase_sql,
            })
            edges.append({"id": f"edge_{last_id}_{supabase_id}", "source": last_id, "target": supabase_id, "sourceHandle": last_port, "targetHandle": "data"})
            last_id, last_port = supabase_id, "data"
            next_cloud_node += 1

        upstream_for_outputs_id, upstream_for_outputs_port = last_id, last_port
        if want_dashboard:
            from core.dashboard_synthesizer import infer_dashboard_theme
            planned_theme = str((ai_plan or {}).get("theme") or "").strip()
            dashboard_theme = infer_dashboard_theme(prompt) or (
                planned_theme if planned_theme in ("light_clean", "dark_ops", "navy_pro", "amber_tactical", "emerald_forest") else "dark_ops"
            )
            chart_type = str((ai_plan or {}).get("chart_type") or "auto").strip().lower()
            dashboard_id = f"node_{next_cloud_node}"
            _add_node(dashboard_id, "output", "Live Dashboard", "output", "default", "layout-dashboard", {"output_mode": "dashboard", "project_id": project_id, "title": title, "chart_type": chart_type, "theme": dashboard_theme}, y_pos=60 if want_alert else 180)
            edges.append({"id": f"edge_{upstream_for_outputs_id}_{dashboard_id}", "source": upstream_for_outputs_id, "target": dashboard_id, "sourceHandle": upstream_for_outputs_port, "targetHandle": "data"})
            next_cloud_node += 1

        if want_alert:
            if want_dashboard:
                x_pos -= 240
            alert_id = f"node_{next_cloud_node}"
            alert_config = {"condition": "always", "metric_key": str(ai_plan.get("alert_metric_key") or ""), "threshold": 0}
            parsed_alert = self._parse_alert_threshold(prompt, ai_plan.get("output_schema") or ai_plan.get("metrics_schema"))
            if parsed_alert:
                alert_config = parsed_alert
            _add_node(alert_id, "output", "Alerts", "output", "default", "bell-ring", {"output_mode": "alert", "project_id": project_id, **alert_config, "message": f"{title}: New data processed"}, y_pos=320 if want_dashboard else 180)
            edges.append({"id": f"edge_{upstream_for_outputs_id}_{alert_id}", "source": upstream_for_outputs_id, "target": alert_id, "sourceHandle": upstream_for_outputs_port, "targetHandle": "data"})
            next_cloud_node += 1

        proj_dir = get_project_dir(project_id)
        os.makedirs(proj_dir, exist_ok=True)
        flow_obj = {
            "status": "success",
            "project_id": project_id if want_dashboard else None,
            "dashboard_url": f"/{project_id}/dashboard" if want_dashboard else None,
            "prompt": prompt,
            "flow_title": title,
            "nodes": nodes,
            "edges": edges,
        }
        count_warning = self._node_count_warning(prompt, len(nodes))
        if count_warning:
            flow_obj["status"] = "needs_review"
            flow_obj["synthesis_warnings"] = [count_warning]
        # Keep requested-but-not-attached files explicit. The workflow may
        # still use other verified live sources, but it must never pretend a
        # corridor/parcel GeoJSON was loaded when the user has not supplied it.
        if any(term in p_low for term in ("geojson", "shapefile", "gpkg", "corridor file", "parcel file")) and not local_info.get("paths"):
            flow_obj["missing_inputs"] = [{
                "type": "geospatial_file",
                "accepted": [".geojson", ".gpkg", ".shp", ".zip"],
                "reason": "A requested vector input was named but no attached file or local path was provided.",
            }]
        with open(os.path.join(proj_dir, "flow.json"), "w", encoding="utf-8") as f:
            json.dump(flow_obj, f, indent=2)
        _emit("build_graph", "Building workflow nodes & connections", "done", f"{len(nodes)} nodes")

        if want_dashboard:
            _emit("synthesize_dashboard", "Synthesizing live dashboard UI", "in_progress")
            # Do not ask the dashboard model to invent a UI before the graph
            # has produced any verified output. The OutputDashboardNode will
            # synthesize the real AI dashboard after it receives live sample
            # data; this keeps creation fast and prevents imagined metrics.
            try:
                synthesize_project_dashboard(project_id=project_id, title=title, prompt=prompt, use_llm=False, flow=flow_obj)
                _emit("synthesize_dashboard", "Synthesizing live dashboard UI", "done", f"/{project_id}/dashboard")
            except Exception as exc:
                logger.warning("Dashboard pre-synthesis deferred until verified node output exists: %s", exc)
                flow_obj.setdefault("synthesis_warnings", []).append(f"Dashboard rendering is deferred until live output is available: {exc}")
                _emit("synthesize_dashboard", "Dashboard synthesis deferred", "warning", str(exc))
        return flow_obj

    def modify_flow(self, current_nodes: List[Dict[str, Any]], current_edges: List[Dict[str, Any]], instruction: str, progress_cb: Optional[Any] = None) -> Dict[str, Any]:
        """Iteratively update an existing workflow without wiping the user's canvas."""
        def _emit(step_id: str, label: str, status: str, detail: str = "") -> None:
            if progress_cb:
                try:
                    progress_cb(step_id, label, status, detail)
                except Exception as exc:
                    logger.debug("Progress callback failed for %s: %s", step_id, exc)

        _emit("inspect_graph", "Inspecting existing workflow graph", "in_progress")
        import copy
        nodes = copy.deepcopy(current_nodes or [])
        edges = copy.deepcopy(current_edges or [])
        inst_low = instruction.lower()

        # An explicit insertion anchor is a hard reference, not a suggestion.
        # Refuse to let a model reinterpret a missing node as a similar one.
        anchor_match = re.search(r"\b(?:after|before)\s+(.+?)(?:\s+to\s+|\s+and\s+|[,.!?;]|$)", inst_low, re.I)
        if anchor_match:
            wanted_anchor = re.sub(r"[^a-z0-9]+", " ", anchor_match.group(1)).strip()
            anchor_exists = any(
                wanted_anchor in {
                    re.sub(r"[^a-z0-9]+", " ", str(node.get("id") or "").lower()).strip(),
                    re.sub(r"[^a-z0-9]+", " ", str((node.get("data") or {}).get("title") or "").lower()).strip(),
                }
                for node in nodes
            )
            if not anchor_exists:
                return {
                    "status": "needs_review",
                    "nodes": copy.deepcopy(current_nodes or []),
                    "edges": copy.deepcopy(current_edges or []),
                    "summary": f"Node was not added: the requested insertion point '{anchor_match.group(1).strip()}' does not exist.",
                    "action_result": {
                        "status": "needs_review",
                        "requested_action": instruction,
                        "action_type": self._classify_edit_action(instruction),
                        "affected_objects": [], "created_objects": [], "updated_objects": [], "deleted_objects": [],
                        "validation_status": "not_run", "persistence_status": "not_saved", "execution_status": "not_executed",
                        "user_facing_summary": f"Node was not added: the requested insertion point '{anchor_match.group(1).strip()}' does not exist.",
                        "error": "Insertion point was not identified.",
                    },
                }

        if self._native_agent_enabled():
            from core.autonomous_agent import AutonomousWorkflowAgent
            if progress_cb:
                _emit("ai_edit_graph", "Updating workflow with the autonomous agent", "in_progress")
            try:
                edited = AutonomousWorkflowAgent().modify(
                    nodes,
                    edges,
                    instruction,
                    {"surface": "workflow_edit", "preserve_unrelated": True},
                )
            except Exception as exc:
                logger.warning("AI graph edit failed; using schema action fallback: %s", exc)
                return self._schema_action_modify_flow(nodes, edges, instruction, progress_cb)
            nodes, edges = edited["nodes"], edited["edges"]
            action = self._classify_edit_action(instruction)
            operation = self._graph_operation_result(current_nodes or [], current_edges or [], nodes, edges, action, edited.get("summary") or instruction)
            if operation["validation_status"] != "passed":
                logger.warning("AI graph edit did not satisfy %s invariants; using schema action fallback", action)
                return self._schema_action_modify_flow(current_nodes or [], current_edges or [], instruction, progress_cb)
            edited["action_result"] = operation
            dashboard = next((n for n in nodes if str(n.get("type") or n.get("data", {}).get("node_type") or "").lower() == "output" and str((n.get("data") or {}).get("config", {}).get("output_mode") or "dashboard") in {"dashboard", "dashboard_and_alert"}), None)
            project_id = (dashboard or {}).get("data", {}).get("config", {}).get("project_id") if dashboard else None
            if project_id and any(token in inst_low for token in ("dashboard", "layout", "theme", "chart", "map", "panel", "widget")):
                from core.dashboard_synthesizer import update_project_dashboard
                update_project_dashboard(project_id, instruction)
            if progress_cb:
                _emit("ai_edit_graph", "Updating workflow with the autonomous agent", "done", edited.get("summary", ""))
            return {
                "status": "success",
                "project_id": project_id,
                "dashboard_url": f"/{project_id}/dashboard" if project_id else None,
                "flow_title": (dashboard or {}).get("data", {}).get("config", {}).get("title", "Updated Workflow"),
                "nodes": nodes,
                "edges": edges,
                "summary": edited.get("summary") or "Updated workflow with a validated minimal graph edit",
                "validation": edited.get("validation"),
                "action_result": edited.get("action_result"),
            }
        # Without a model, use a conservative registry/schema fallback. It
        # applies only unambiguous structural edits (explicit node IDs,
        # numeric bboxes, local files, and registered node types) and reports
        # natural-language requests that require semantic reasoning instead of
        # guessing through a keyword table.
        return self._deterministic_modify_flow(nodes, edges, instruction, progress_cb)

    def _deterministic_modify_flow(
        self,
        nodes: List[Dict[str, Any]],
        edges: List[Dict[str, Any]],
        instruction: str,
        progress_cb: Optional[Any] = None,
    ) -> Dict[str, Any]:
        return self._schema_action_modify_flow(nodes, edges, instruction, progress_cb)

    @staticmethod
    def _classify_edit_action(instruction: str) -> str:
        """Classify an edit by its operation verb, independent of data domain."""
        text = str(instruction or "").strip().lower()
        action_patterns = (
            ("duplicate", r"\b(duplicate|copy|clone|doosra|ek aur)\b"),
            ("connect", r"\b(connect|link|join|jodo|jod do|connect karo)\b"),
            ("delete", r"\b(delete|remove|drop|hatao|mitao|nikal)\b"),
            ("replace", r"\b(replace|swap|badal kar|replace karo)\b"),
            ("disable", r"\b(disable|turn off|band karo|rok do)\b"),
            ("enable", r"\b(enable|turn on|chalu karo|shuru karo)\b"),
            ("move", r"\b(move|reposition|shift|drag|place|move karo|hata kar rakho)\b"),
            ("resize", r"\b(resize|size|width|height|bada|chhota|dimensions?)\b"),
            ("add", r"\b(add|create|insert|another|new|lagao|jodo|banao|dikhao|show)\b"),
            ("update", r"\b(update|modify|change|edit|set|increase|decrease|badhao|badlo|modify karo)\b"),
            ("execute", r"\b(run|execute|chalao|chalana)\b"),
        )
        for action, pattern in action_patterns:
            if re.search(pattern, text, re.I):
                return action
        return "unknown"

    @staticmethod
    def _node_text(node: Dict[str, Any]) -> str:
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        cfg = data.get("config") if isinstance(data.get("config"), dict) else {}
        return " ".join(str(value or "") for value in (
            node.get("id"), node.get("type"), node.get("originalType"), data.get("title"), data.get("node_type"),
            data.get("description"), data.get("capabilities"), cfg.get("source"), cfg.get("collection"),
            cfg.get("adapter"), cfg.get("engine"), cfg.get("operation"), cfg.get("backend"), cfg.get("output_mode"),
        )).lower()

    @classmethod
    def _select_edit_target(cls, nodes: List[Dict[str, Any]], instruction: str, *, prefer_types: Optional[set] = None) -> Optional[Dict[str, Any]]:
        text = str(instruction or "").lower()
        ids = re.findall(r"\b(?:node|n)[_-]?[a-z0-9_-]+\b", text, flags=re.I)
        for raw_id in ids:
            wanted = raw_id.replace("-", "_").lower()
            match = next((node for node in nodes if str(node.get("id", "")).lower() == wanted), None)
            if match:
                return match
        candidates = [node for node in nodes if not prefer_types or str(node.get("type") or node.get("data", {}).get("node_type")) in prefer_types]
        if not candidates:
            candidates = list(nodes)
        # Match existing node labels/capabilities by token overlap. This is a
        # schema-derived lookup, not a domain/city keyword table.
        tokens = {token for token in re.findall(r"[a-z0-9_]+", text) if len(token) > 2}
        scored = []
        for node in candidates:
            node_tokens = set(re.findall(r"[a-z0-9_]+", cls._node_text(node)))
            score = len(tokens & node_tokens)
            if score:
                scored.append((score, node))
        return max(scored, key=lambda item: item[0])[1] if scored else (candidates[0] if len(candidates) == 1 else None)

    @staticmethod
    def _graph_operation_result(original_nodes: List[Dict[str, Any]], original_edges: List[Dict[str, Any]],
                                nodes: List[Dict[str, Any]], edges: List[Dict[str, Any]], action: str,
                                summary: str, *, status: str = "success", affected: Optional[List[str]] = None,
                                error: Optional[str] = None) -> Dict[str, Any]:
        before_ids = {str(node.get("id")) for node in original_nodes}
        after_ids = {str(node.get("id")) for node in nodes}
        before_edge_ids = {str(edge.get("id")) for edge in original_edges}
        after_edge_ids = {str(edge.get("id")) for edge in edges}
        created = sorted(after_ids - before_ids)
        deleted = sorted(before_ids - after_ids)
        updated = sorted(
            str(after.get("id")) for after in nodes
            if str(after.get("id")) in before_ids
            and next((before for before in original_nodes if str(before.get("id")) == str(after.get("id"))), None) != after
        )
        created_edges = sorted(after_edge_ids - before_edge_ids)
        valid_edge_refs = all(edge.get("source") in after_ids and edge.get("target") in after_ids for edge in edges)
        action_ok = {
            "add": bool(created), "duplicate": bool(created), "delete": bool(deleted),
            "remove": bool(deleted), "update": bool(updated), "modify": bool(updated),
            "replace": bool(updated or created or deleted), "connect": bool(created_edges) and valid_edge_refs,
            "enable": bool(updated), "disable": bool(updated), "move": bool(updated), "resize": bool(updated),
        }.get(action, bool(created or updated or deleted or created_edges))
        validation_status = "passed" if action_ok and valid_edge_refs else "failed"
        execution_status = status if status != "success" or validation_status == "passed" else "failed"
        return {
            "status": execution_status,
            "requested_action": summary,
            "action_type": action,
            "affected_objects": affected or sorted(set(created + updated + deleted)),
            "created_objects": created + created_edges,
            "updated_objects": updated,
            "deleted_objects": deleted,
            "validation_status": validation_status,
            "persistence_status": "pending",
            "execution_status": execution_status,
            "user_facing_summary": summary if execution_status == "success" else (error or summary),
            "error": error,
        }

    def _schema_action_modify_flow(self, current_nodes: List[Dict[str, Any]], current_edges: List[Dict[str, Any]], instruction: str, progress_cb: Optional[Any] = None) -> Dict[str, Any]:
        from core.autonomous_agent import AutonomousWorkflowAgent
        from core.nodes.base import NodeRegistry
        from core.workflow_model import normalize_workflow

        original_nodes, original_edges = normalize_workflow(current_nodes or [], current_edges or [])
        nodes, edges = copy.deepcopy(original_nodes), copy.deepcopy(original_edges)
        NodeRegistry.load_builtins()
        catalog = NodeRegistry.get_catalog(include_extended=True)
        baseline_validation = AutonomousWorkflowAgent.validate(original_nodes, original_edges)
        baseline_errors = set(baseline_validation.get("errors") or [])
        action = self._classify_edit_action(instruction)
        text = str(instruction or "").strip()
        low = text.lower()
        changes: List[str] = []
        affected: List[str] = []

        if action in {"delete", "remove"}:
            # Support deleting multiple named targets in one request without
            # leaving dangling or cross-connected edges between unrelated branches.
            # Keep only delete/remove clauses (drop trailing reconnect/keep/do-not instructions).
            delete_sentences = [
                sent.strip() for sent in re.split(r"[.!?\n]+", text)
                if sent.strip() and re.search(r"\b(delete|remove|drop|hatao|mitao|nikal|use nahi|nahi hoga|don't use|do not use)\b", sent, re.I)
            ]
            delete_text = ". ".join(delete_sentences) if delete_sentences else text
            cleaned_clauses: List[str] = []
            for sent in re.split(r"[.!?\n]+", delete_text):
                head = re.split(r"\b(?:and\s+)?(?:reconnect|connect|keep|preserve|without\s+replacing|do not|don't)\b", sent, maxsplit=1, flags=re.I)[0].strip()
                if head:
                    cleaned_clauses.extend(c.strip() for c in re.split(r"(?:,|\band\b|\baur\b|;)+", head, flags=re.I) if c.strip())
            matched_targets: List[Dict[str, Any]] = []
            seen_target_ids: set = set()
            stop = {"delete", "remove", "drop", "hatao", "mitao", "nikal", "node", "nodes", "the", "and", "from", "use", "nahi", "hoga", "ka", "ki", "ke", "do", "not", "generic", "reconnect", "directly", "to", "a", "an", "llm"}
            for clause in cleaned_clauses:
                clause_low = clause.lower()
                c_tokens = {tok for tok in re.findall(r"[a-z0-9_]+", clause_low) if len(tok) > 1 and tok not in stop}
                if not c_tokens:
                    continue
                for candidate in nodes:
                    cid = str(candidate.get("id"))
                    if cid in seen_target_ids:
                        continue
                    ctext_tokens = set(re.findall(r"[a-z0-9_]+", self._node_text(candidate)))
                    # Require exact id/type match OR multi-token match (single token only if it matches title/id directly and length >= 4)
                    # Workflow normalization maps legacy specialized types
                    # (for example `alert`) onto universal nodes. Include the
                    # original type and configured capability in the target
                    # text so legacy user language still identifies that node.
                    candidate_data = candidate.get("data") if isinstance(candidate.get("data"), dict) else {}
                    candidate_config = candidate_data.get("config") if isinstance(candidate_data.get("config"), dict) else {}
                    c_type_phrases = [str(value or "").lower().replace("_", " ").strip() for value in (
                        candidate.get("type"), candidate.get("originalType"), candidate_data.get("node_type"),
                        candidate_config.get("output_mode"), candidate_config.get("engine"), candidate_config.get("operation"),
                    )]
                    c_title_tokens = set(re.findall(r"[a-z0-9_]+", str((candidate.get("data") or {}).get("title") or "").lower())) - stop
                    if (
                        (cid.lower() in re.findall(r"[a-z0-9_]+", clause_low) and len(cid) >= 3)
                        or any(phrase and phrase in clause_low for phrase in c_type_phrases)
                        or len(c_tokens & ctext_tokens) >= 2
                        or (len(c_tokens) == 1 and bool(c_tokens & c_title_tokens) and any(len(t) >= 4 for t in c_tokens))
                    ):
                        matched_targets.append(candidate)
                        seen_target_ids.add(cid)
            if not matched_targets and cleaned_clauses:
                target_query = ", ".join(cleaned_clauses)
                target_low = target_query.lower()
                target = self._select_edit_target(nodes, target_query)
                if target and str(target.get("id")) in {str(n.get("id")) for n in nodes}:
                    # Verify real lexical match so a missing target never deletes an unrelated node.
                    q_tokens = {tok for tok in re.findall(r"[a-z0-9_]+", target_low) if len(tok) > 2 and tok not in stop}
                    t_tokens = set(re.findall(r"[a-z0-9_]+", self._node_text(target)))
                    if (len(q_tokens & t_tokens) >= 1 and str(target.get("type") or "") in target_low) or len(q_tokens & t_tokens) >= 2:
                        matched_targets = [target]
            if not matched_targets:
                return {
                    "status": "needs_review",
                    "nodes": copy.deepcopy(current_nodes or []),
                    "edges": copy.deepcopy(current_edges or []),
                    "summary": "No changes applied: no matching node was found to remove.",
                    "action_result": self._graph_operation_result(current_nodes or [], current_edges or [], current_nodes or [], current_edges or [], action, text, status="needs_review", error="no matching node"),
                }
            # Preserve external port handles by splicing each removed node's direct
            # upstream to its own direct downstream (never cross-connecting branches).
            for target in matched_targets:
                target_id = str(target.get("id"))
                affected.append(target_id)
                incoming = [e for e in edges if str(e.get("target")) == target_id]
                outgoing = [e for e in edges if str(e.get("source")) == target_id]
                edges = [e for e in edges if str(e.get("source")) != target_id and str(e.get("target")) != target_id]
                for up in incoming:
                    for down in outgoing:
                        if str(up.get("source")) == str(down.get("target")):
                            continue
                        new_edge = {
                            "id": f"edge_{up['source']}_{down['target']}",
                            "source": up["source"],
                            "target": down["target"],
                            "sourceHandle": up.get("sourceHandle") or "result",
                            "targetHandle": down.get("targetHandle") or "result",
                        }
                        if not any(
                            str(e.get("source")) == str(new_edge["source"]) and str(e.get("target")) == str(new_edge["target"])
                            for e in edges
                        ):
                            edges.append(new_edge)
                nodes = [n for n in nodes if str(n.get("id")) != target_id]
                changes.append(f"removed {target_id}")
        elif action == "connect":
            ids = re.findall(r"\b(?:node|n)[_-]?[a-z0-9_-]+\b", low, flags=re.I)
            chosen = [next((node for node in nodes if str(node.get("id", "")).lower() == item.replace("-", "_").lower()), None) for item in ids]
            chosen = [node for node in chosen if node]
            if len(chosen) < 2:
                candidates = [node for node in nodes if any(token in self._node_text(node) for token in re.findall(r"[a-z0-9_]+", low) if len(token) > 3)]
                chosen = candidates[:2]
            if len(chosen) < 2:
                return {"status": "needs_review", "nodes": nodes, "edges": edges, "summary": "I could not identify both existing nodes to connect.", "action_result": self._graph_operation_result(original_nodes, original_edges, nodes, edges, action, text, status="needs_review", error="Two existing nodes are required.")}
            source, target = chosen[0], chosen[1]
            edge_id = f"edge_{source['id']}_{target['id']}"
            if not any(str(edge.get("source")) == str(source["id"]) and str(edge.get("target")) == str(target["id"]) for edge in edges):
                edges.append({"id": edge_id, "source": source["id"], "target": target["id"], "sourceHandle": "output", "targetHandle": "input"})
            affected.extend([str(source["id"]), str(target["id"])]); changes.append(f"connected {source['id']} to {target['id']}")
        elif action in {"duplicate"}:
            target = self._select_edit_target(nodes, text)
            if not target:
                return {"status": "needs_review", "nodes": nodes, "edges": edges, "summary": "I could not identify the existing object to duplicate.", "action_result": self._graph_operation_result(original_nodes, original_edges, nodes, edges, action, text, status="needs_review", error="Target object was not identified.")}
            clone = copy.deepcopy(target); old_id = str(target["id"]); new_id = f"{old_id}_copy"
            used = {str(node.get("id")) for node in nodes}; suffix = 2
            while new_id in used:
                new_id = f"{old_id}_copy_{suffix}"; suffix += 1
            clone["id"] = new_id; clone.setdefault("data", {})["title"] = f"{clone['data'].get('title') or old_id} (Copy)"
            nodes.append(clone); affected.append(new_id); changes.append(f"duplicated {old_id} as {new_id}")
        elif action in {"enable", "disable"}:
            target = self._select_edit_target(nodes, text)
            if not target:
                return {"status": "needs_review", "nodes": nodes, "edges": edges, "summary": "I could not identify the existing object to enable or disable.", "action_result": self._graph_operation_result(original_nodes, original_edges, nodes, edges, action, text, status="needs_review", error="Target object was not identified.")}
            target["disabled"] = action == "disable"; target.setdefault("parameters", {})["disabled"] = action == "disable"; affected.append(str(target["id"])); changes.append(f"{'disabled' if action == 'disable' else 'enabled'} {target['id']}")
        elif action in {"add", "replace"}:
            if action == "add" and re.search(r"\b(display|show|dikhao|dikhana)\b", low, re.I) and not re.search(r"\b(boundary|border|polygon|सीमा|https?://|\.geojson|\.gpkg|\.shp)\b", low, re.I):
                result = self._graph_operation_result(original_nodes, original_edges, original_nodes, original_edges, action, text, status="needs_review", error="A real display layer requires a verified geometry, file, or endpoint.")
                return {"status": "needs_review", "nodes": original_nodes, "edges": original_edges, "summary": "Nothing was displayed: provide a verified geometry, file, or endpoint.", "action_result": result}
            if action == "add" and re.search(r"\b(dashboard|chart|graph|visualization|widget|panel)\b", low, re.I):
                dashboard = next((node for node in nodes if str(node.get("type") or node.get("data", {}).get("node_type")) == "output" and str((node.get("data") or {}).get("config", {}).get("output_mode") or "dashboard") in {"dashboard", "dashboard_and_alert"}), None)
                if dashboard:
                    cfg = dashboard.setdefault("data", {}).setdefault("config", {})
                    components = cfg.setdefault("visualization_components", [])
                    if not isinstance(components, list):
                        components = [components]
                    component_id = f"chart_{len(components) + 1}"
                    components.append({"id": component_id, "type": "chart", "data_key": "dashboard.chart", "selection": "data-driven"})
                    cfg["visualization_components"] = components
                    cfg.setdefault("chart_type", "auto")
                    affected.append(str(dashboard["id"])); changes.append(f"added dashboard chart component {component_id}")
                    validation = AutonomousWorkflowAgent.validate(nodes, edges)
                    if set(validation.get("errors") or []) - baseline_errors:
                        result = self._graph_operation_result(original_nodes, original_edges, nodes, edges, action, text, status="failed", affected=affected, error="; ".join(validation["errors"]))
                        return {"status": "failed", "nodes": original_nodes, "edges": original_edges, "summary": result["error"], "validation": validation, "action_result": result}
                    result = self._graph_operation_result(original_nodes, original_edges, validation["nodes"], validation["edges"], action, ", ".join(changes), affected=affected)
                    result["created_objects"].append(component_id)
                    result["validation_status"] = "passed"
                    return {"status": "success", "nodes": validation["nodes"], "edges": validation["edges"], "summary": ", ".join(changes), "validation": validation, "action_result": result}
            boundary = re.search(r"(?:add|create|show|display|lagao|jodo|banao)\s+(?P<place>.+?)\s+(?:boundary|border|polygon|सीमा)", text, re.I) or re.search(r"(?P<place>[A-Za-z][A-Za-z .'-]{2,})\s+(?:boundary|border|polygon)", text, re.I)
            if boundary:
                place = re.sub(r"\s+(?:ki|ka|ke|kī|kā|ke)\s*$", "", boundary.group("place"), flags=re.I).strip(" ,.!?")
                schema = next((item for item in catalog if item.get("node_type") == "data"), None)
                if not schema:
                    return {"status": "needs_review", "nodes": nodes, "edges": edges, "summary": "No registered data capability can provide a boundary layer.", "action_result": self._graph_operation_result(original_nodes, original_edges, nodes, edges, action, text, status="needs_review", error="Boundary capability is unavailable.")}
                node_id = f"boundary_{re.sub(r'[^a-z0-9]+', '_', place.lower()).strip('_') or 'layer'}"
                used = {str(node.get("id")) for node in nodes}; base = node_id; index = 2
                while node_id in used:
                    node_id = f"{base}_{index}"; index += 1
                node = {"id": node_id, "type": "data", "position": {"x": 240 + len(nodes) * 220, "y": 180}, "data": {"title": f"Boundary • {place}", "node_type": "data", "category": schema.get("category", "data"), "worker_tag": schema.get("worker_tag", "gis"), "icon": schema.get("icon", "database"), "config": {"adapter": "catalog", "source": "openstreetmap", "collection": "boundary", "place_name": place, "bbox": "", "limit": 5, "clip_to_bbox": False}}}
                nodes.append(node); affected.append(node_id); changes.append(f"added boundary layer for {place}")
            else:
                subject_text = re.sub(r"\b(?:after|before)\s+.+?(?=\s+\bto\b|\s+\band\b|$)", " ", low, flags=re.I)
                subject_text = re.sub(r"\bto\s+.+$", " ", subject_text, flags=re.I)
                stop_tokens = {"add", "create", "insert", "new", "another", "node", "step", "component", "source", "the", "and", "a", "an", "to", "with"}
                tokens = {token for token in re.findall(r"[a-z0-9_]+", subject_text) if len(token) > 1 and token not in stop_tokens}

                def _resolve_requested_universal_spec(clause_txt: str) -> Optional[Tuple[Dict[str, Any], Dict[str, Any], str]]:
                    cl = clause_txt.lower()
                    cat_map = {item["node_type"]: item for item in catalog}
                    if re.search(r"\b(ai_prompt|ai prompt|llm|summarize|summary)\b", cl) and "processing" in cat_map:
                        return cat_map["processing"], {"engine": "ai_llm", "output_mode": "text"}, "AI / LLM Prompt"
                    if re.search(r"\b(sam3|segmentation|external model)\b", cl) and "processing" in cat_map:
                        return cat_map["processing"], {"engine": "external_model", "model_provider": "replicate"}, "External Vision Model"
                    if re.search(r"\b(python|processing|process|script|compute)\b", cl) and "processing" in cat_map:
                        return cat_map["processing"], {"engine": "python"}, "Processing"
                    if re.search(r"\b(alert|alerts|notification|notify)\b", cl) and "output" in cat_map:
                        return cat_map["output"], {"output_mode": "alert", "condition": "always"}, "Alerts"
                    if re.search(r"\b(report)\b", cl) and "output" in cat_map:
                        return cat_map["output"], {"output_mode": "report"}, "Scientific Report"
                    if re.search(r"\b(export)\b", cl) and "output" in cat_map:
                        return cat_map["output"], {"output_mode": "export", "export_format": "geojson"}, "Data Export"
                    if re.search(r"\b(condition|if|branch)\b", cl) and "logic" in cat_map:
                        return cat_map["logic"], {"operation": "condition", "expression": "True"}, "Condition (If)"
                    if re.search(r"\b(switch|router)\b", cl) and "logic" in cat_map:
                        return cat_map["logic"], {"operation": "switch"}, "Switch Router"
                    if re.search(r"\b(loop|iterate)\b", cl) and "logic" in cat_map:
                        return cat_map["logic"], {"operation": "loop", "max_iterations": 1000}, "Loop"
                    if re.search(r"\b(merge)\b", cl) and "logic" in cat_map:
                        return cat_map["logic"], {"operation": "merge", "mode": "append"}, "Merge"
                    if re.search(r"\b(storage|store|cache|supabase|database)\b", cl) and "storage" in cat_map:
                        backend = "database" if re.search(r"\b(supabase|database|sql)\b", cl) else ("cache" if "cache" in cl else "local")
                        return cat_map["storage"], {"backend": backend}, "Storage"
                    if re.search(r"\b(data\s+source|api|http|local_data|local file|feed)\b", cl) and "data" in cat_map:
                        adapter = "api" if re.search(r"\b(api|http)\b", cl) else ("local" if "local" in cl else "catalog")
                        return cat_map["data"], {"adapter": adapter}, "Data"
                    return None

                def _schema_score(item: Dict[str, Any]) -> int:
                    identity = set(re.findall(r"[a-z0-9_]+", " ".join(str(item.get(k) or "") for k in ("node_type", "title")).lower()))
                    details = set(re.findall(r"[a-z0-9_]+", " ".join(str(item.get(k) or "") for k in ("description", "capabilities")).lower()))
                    return 3 * len(tokens & identity) + len(tokens & details)

                ranked = sorted(catalog, key=_schema_score, reverse=True)
                # Resolve compound additions from their first requested clause,
                # then let the clause loop below add the remaining requested
                # capabilities. A whole sentence containing both "alert" and
                # "Python" used to select Processing twice and drop the alert.
                primary_clause = re.split(r"\band\b", subject_text, maxsplit=1, flags=re.I)[0].strip()
                explicit_spec = _resolve_requested_universal_spec(primary_clause or subject_text)
                if explicit_spec:
                    schema, preset_cfg, custom_title = explicit_spec
                else:
                    schema = ranked[0] if ranked and ranked[0].get("node_type") != "trigger" and _schema_score(ranked[0]) > 0 else None
                    preset_cfg, custom_title = {}, (schema.get("title") if schema else "")
                if not schema:
                    return {
                        "status": "needs_review",
                        "nodes": copy.deepcopy(current_nodes or []),
                        "edges": copy.deepcopy(current_edges or []),
                        "summary": "I could not apply this edit: no registered capability matched the requested component.",
                        "action_result": self._graph_operation_result(current_nodes or [], current_edges or [], current_nodes or [], current_edges or [], action, text, status="needs_review", error="No registered capability matched."),
                    }
                after_match = re.search(r"\bafter\s+(.+?)(?:\s+to\s+|\s+and\s+|[,.!?;]|$)", low, re.I)
                after_target = None
                if after_match:
                    wanted = re.sub(r"[^a-z0-9]+", " ", after_match.group(1)).strip()
                    after_target = next(
                        (
                            item for item in nodes
                            if wanted in {
                                re.sub(r"[^a-z0-9]+", " ", str(item.get("id") or "").lower()).strip(),
                                re.sub(r"[^a-z0-9]+", " ", str((item.get("data") or {}).get("title") or "").lower()).strip(),
                            }
                        ),
                        None,
                    )
                    if not after_target:
                        result = self._graph_operation_result(current_nodes or [], current_edges or [], current_nodes or [], current_edges or [], action, text, status="needs_review", error=f"The requested insertion point '{after_match.group(1).strip()}' does not exist.")
                        return {"status": "needs_review", "nodes": copy.deepcopy(current_nodes or []), "edges": copy.deepcopy(current_edges or []), "summary": result["error"], "action_result": result}
                node_id = f"node_{len(nodes) + 1}"; used = {str(node.get("id")) for node in nodes}; suffix = 2
                while node_id in used:
                    node_id = f"node_{len(nodes) + suffix}"; suffix += 1
                cfg = {field.get("name"): field.get("default") for field in schema.get("config_schema", []) if field.get("default") is not None}
                cfg.update(preset_cfg)
                if cfg.get("engine") == "ai_llm":
                    goal_match = re.search(r"\bto\s+(.+)$", text, re.I)
                    if goal_match:
                        cfg["user_prompt"] = goal_match.group(1).strip().rstrip(".")
                if schema.get("node_type") == "data":
                    sibling = next((item for item in nodes if str(item.get("type") or item.get("data", {}).get("node_type")) == "data"), None)
                    if sibling:
                        cfg = {**copy.deepcopy((sibling.get("data") or {}).get("config") or {}), **preset_cfg}
                nodes.append({"id": node_id, "type": schema.get("node_type"), "position": {"x": 240 + len(nodes) * 220, "y": 180}, "data": {"title": custom_title or schema.get("title") or schema.get("node_type"), "node_type": schema.get("node_type"), "category": schema.get("category"), "worker_tag": schema.get("worker_tag"), "icon": schema.get("icon"), "config": cfg}})
                new_type = schema.get("node_type")
                new_out_port = "data" if new_type in {"data", "storage"} else ("output" if new_type == "output" else "result")
                if after_target:
                    after_id = str(after_target["id"])
                    after_type = str(after_target.get("type") or after_target.get("data", {}).get("node_type"))
                    outgoing = [e for e in edges if str(e.get("source")) == after_id]
                    if outgoing:
                        edges = [e for e in edges if str(e.get("source")) != after_id]
                        edges.append({"id": f"edge_{after_id}_{node_id}", "source": after_id, "target": node_id, "sourceHandle": outgoing[0].get("sourceHandle") or ("data" if after_type in {"data", "storage"} else "result"), "targetHandle": "data"})
                        for out_edge in outgoing:
                            edges.append({"id": f"edge_{node_id}_{out_edge['target']}", "source": node_id, "target": out_edge["target"], "sourceHandle": new_out_port, "targetHandle": out_edge.get("targetHandle") or "data"})
                    else:
                        source_port = "data" if after_type in {"data", "storage"} else ("output" if after_type == "output" else "result")
                        edges.append({"id": f"edge_{after_id}_{node_id}", "source": after_id, "target": node_id, "sourceHandle": source_port, "targetHandle": "data"})
                else:
                    downstream = next((item for item in nodes[:-1] if str(item.get("type") or item.get("data", {}).get("node_type")) in {"processing", "output"}), None)
                    if downstream and new_type == "data":
                        edges.append({"id": f"edge_{node_id}_{downstream['id']}", "source": node_id, "target": downstream["id"], "sourceHandle": "data", "targetHandle": "data"})
                    upstream = next((item for item in reversed(nodes[:-1]) if str(item.get("type") or item.get("data", {}).get("node_type")) in {"data", "storage", "processing", "logic"}), None)
                    if upstream and new_type != "data":
                        upstream_type = str(upstream.get("type") or upstream.get("data", {}).get("node_type"))
                        edges.append({"id": f"edge_{upstream['id']}_{node_id}", "source": upstream["id"], "target": node_id, "sourceHandle": "data" if upstream_type in {"data", "storage"} else "result", "targetHandle": "data"})
                affected.append(node_id); changes.append(f"added registered {new_type} as {node_id}")
                if re.search(r"\band\b", low, re.I):
                    clauses_after_and = re.split(r"\band\b", subject_text, flags=re.I)[1:]
                    for extra_clause in clauses_after_and:
                        extra_spec = _resolve_requested_universal_spec(extra_clause)
                        if extra_spec:
                            extra, extra_preset, extra_title = extra_spec
                        else:
                            extra = next((r for r in ranked if r.get("node_type") not in {new_type, "trigger"} and _schema_score(r) > 0), None)
                            extra_preset, extra_title = {}, (extra.get("title") if extra else "")
                        if not extra:
                            continue
                        extra_type = extra.get("node_type")
                        extra_id = f"node_{len(nodes) + 1}"
                        extra_cfg = {field.get("name"): field.get("default") for field in extra.get("config_schema", []) if field.get("default") is not None}
                        extra_cfg.update(extra_preset)
                        nodes.append({"id": extra_id, "type": extra_type, "position": {"x": 240 + len(nodes) * 220, "y": 260}, "data": {"title": extra_title or extra.get("title") or extra_type, "node_type": extra_type, "category": extra.get("category"), "worker_tag": extra.get("worker_tag"), "icon": extra.get("icon"), "config": extra_cfg}})
                        if extra_type != "data":
                            prior = nodes[-2]
                            prior_type = str(prior.get("type") or prior.get("data", {}).get("node_type"))
                            prior_port = "data" if prior_type in {"data", "storage"} else ("output" if prior_type == "output" else "result")
                            edges.append({"id": f"edge_{prior['id']}_{extra_id}", "source": prior["id"], "target": extra_id, "sourceHandle": prior_port, "targetHandle": "data"})
                        affected.append(extra_id); changes.append(f"added registered {extra_type} as {extra_id}")
                        break
        elif action in {"update", "modify", "move", "resize"}:
            target = self._select_edit_target(nodes, text)
            bbox_match = re.search(r"(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", text)
            if not target:
                return {"status": "needs_review", "nodes": nodes, "edges": edges, "summary": "I could not identify the existing object to update.", "action_result": self._graph_operation_result(original_nodes, original_edges, nodes, edges, action, text, status="needs_review", error="Target object was not identified.")}
            cfg = target.setdefault("data", {}).setdefault("config", {}); affected.append(str(target["id"]))
            threshold_match = re.search(r"(?:threshold|limit| सीमा)\s*(?:to|=|:)?\s*(-?\d+(?:\.\d+)?)", text, re.I)
            coordinate_match = re.search(r"(?:to|at|position\s*(?:to|at)?|x\s*[:=])\s*(-?\d+(?:\.\d+)?)\s*(?:,|\s+and\s+|\s+)\s*(-?\d+(?:\.\d+)?)", text, re.I)
            x_match = re.search(r"\bx\s*[:=]\s*(-?\d+(?:\.\d+)?)", text, re.I)
            y_match = re.search(r"\by\s*[:=]\s*(-?\d+(?:\.\d+)?)", text, re.I)
            width_match = re.search(r"\bwidth\s*(?:to|=|:)?\s*(\d+(?:\.\d+)?)", text, re.I)
            height_match = re.search(r"\bheight\s*(?:to|=|:)?\s*(\d+(?:\.\d+)?)", text, re.I)
            t_type = str(target.get("type") or target.get("data", {}).get("node_type"))
            if action == "move" and (coordinate_match or (x_match and y_match)):
                x_value = float((coordinate_match or x_match).group(1))
                y_value = float(coordinate_match.group(2) if coordinate_match else y_match.group(1))
                target.setdefault("position", {})["x"] = x_value
                target.setdefault("position", {})["y"] = y_value
                changes.append(f"moved {target['id']} to ({x_value:g}, {y_value:g})")
            elif action == "resize" and (width_match or height_match):
                if width_match:
                    target.setdefault("style", {})["width"] = float(width_match.group(1))
                if height_match:
                    target.setdefault("style", {})["height"] = float(height_match.group(1))
                changes.append(f"resized {target['id']}")
            elif threshold_match and (t_type in {"output", "alert"} or "threshold" in cfg):
                cfg["threshold"] = float(threshold_match.group(1)); changes.append(f"updated alert threshold on {target['id']}")
            elif bbox_match and (t_type == "data" or "bbox" in cfg):
                cfg["bbox"] = ",".join(bbox_match.group(i) for i in range(1, 5)); changes.append(f"updated bbox on {target['id']}")
            else:
                return {"status": "needs_review", "nodes": nodes, "edges": edges, "summary": "The requested property was not explicit enough to update safely.", "action_result": self._graph_operation_result(original_nodes, original_edges, nodes, edges, action, text, status="needs_review", error="No schema-safe property change was identified.")}
        else:
            return {
                "status": "needs_review",
                "nodes": copy.deepcopy(current_nodes or []),
                "edges": copy.deepcopy(current_edges or []),
                "summary": "I could not apply this edit safely because the requested action was not recognized.",
                "action_result": self._graph_operation_result(current_nodes or [], current_edges or [], current_nodes or [], current_edges or [], action, text, status="needs_review", error="Unknown action."),
            }

        validation = AutonomousWorkflowAgent.validate(nodes, edges)
        if set(validation.get("errors") or []) - baseline_errors:
            result = self._graph_operation_result(original_nodes, original_edges, nodes, edges, action, text, status="failed", affected=affected, error="; ".join(validation["errors"]))
            result["validation_status"] = "failed"
            return {"status": "failed", "nodes": original_nodes, "edges": original_edges, "summary": result["error"], "validation": validation, "action_result": result}
        summary = ", ".join(changes)
        result = self._graph_operation_result(original_nodes, original_edges, validation["nodes"], validation["edges"], action, summary, affected=affected)
        if result["validation_status"] != "passed":
            result["status"] = "failed"
            return {"status": "failed", "nodes": original_nodes, "edges": original_edges, "summary": result["user_facing_summary"], "validation": validation, "action_result": result}
        return {"status": "success", "nodes": validation["nodes"], "edges": validation["edges"], "summary": summary, "validation": validation, "action_result": result}

    def synthesize_autonomous_node(
        self,
        user_intent: str,
        stage_role: Optional[str] = None,
        stage_index: int = 1,
        overall_goal: Optional[str] = None,
        category: Optional[str] = None,
        category_color: Optional[str] = None,
        studio_type: Optional[str] = None,
        icon: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create metadata from the registered capability schema."""
        from core.nodes.base import NodeRegistry
        NodeRegistry.load_builtins()
        catalog = NodeRegistry.get_catalog(include_extended=True)
        title = str(stage_role or user_intent or "Autonomous Step").strip()
        normalized_title = re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()
        schema = next(
            (item for item in catalog if re.sub(r"[^a-z0-9]+", " ", str(item.get("title", "")).lower()).strip() == normalized_title),
            {},
        )
        controls = [
            {"id": field.get("name"), "type": field.get("field_type", "text"), "label": field.get("label"), "default": field.get("default"), **({"options": field.get("options")} if field.get("options") else {})}
            for field in schema.get("config_schema", [])
        ]
        return {
            "title": title,
            "role": str(stage_role or title),
            "intent": user_intent,
            "node_type": schema.get("node_type", ""),
            "category": schema.get("category", ""),
            "icon": schema.get("icon", ""),
            "description": schema.get("description", ""),
            "user_prompt": user_intent,
            "endpoint_url": (re.search(r"https?://[^\s,\"']+", user_intent or "", re.I) or [""])[0],
            "generated_code": (
                "def run(inputs, config, ctx):\n"
                "    data = inputs.get('data') or inputs.get('result') or inputs\n"
                "    if data is None or data == {}:\n"
                "        return {'status': 'failed', 'error': 'No verified input was supplied'}\n"
                "    return {'status': 'success', 'data': data, 'metrics': {'input_received': True}}\n"
            ),
            "ui_schema": {"window_title": title, "controls": controls},
        }

    def _generate_project_title(self, intent: str) -> str:
        """Create a concise automatic project name with five or six words."""
        stop_words = {
            "build", "create", "make", "new", "workflow", "pipeline", "project", "please",
            "using", "with", "and", "then", "from", "for", "the", "a", "an", "to", "of",
            "show", "display", "fetch", "get", "run", "execute", "local", "real", "data",
        }
        raw_words = re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]*", intent or "")
        words = []
        seen = set()
        for word in raw_words:
            low = word.lower()
            if len(low) <= 2 or low in stop_words or low in seen:
                continue
            seen.add(low)
            words.append(word)
            if len(words) == 4:
                break

        if not words:
            words = ["Autonomous", "Geospatial"]
        return " ".join(words[:6]).title()

    def execute_custom_code(
        self,
        python_code: str,
        runtime_inputs: Optional[Dict[str, Any]] = None,
        user_files: Optional[list] = None,
        config: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Run custom Python code inside the hardened isolated subprocess sandbox."""
        from core.code_sandbox import execute_isolated_python

        cfg = config if isinstance(config, dict) else {}
        allowed = [
            item.strip()
            for item in str(cfg.get("allowed_imports") or "").split(",")
            if item.strip()
        ]
        package_paths = [
            item.strip()
            for item in str(cfg.get("package_paths") or "").split(",")
            if item.strip()
        ]
        try:
            res = execute_isolated_python(
                python_code,
                inputs=runtime_inputs or {},
                config=cfg,
                user_files=user_files or [],
                timeout_seconds=cfg.get("timeout_seconds", 30),
                allowed_imports=allowed or None,
                package_paths=package_paths or None,
                scientific_mode=bool(cfg.get("scientific_mode", False)),
            )
            return {
                "status": "success",
                "result": res.get("result"),
                "logs": res.get("logs", []),
            }
        except Exception as exc:
            return {
                "status": "error",
                "error": str(exc),
                "logs": getattr(exc, "logs", []),
            }
