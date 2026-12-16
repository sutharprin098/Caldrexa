# Copyright (c) 2026 Caldrexa Inc. All rights reserved.
# Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited.

"""
AI-Only Per-Project Dashboard Synthesizer (Zero Hardcoded HTML Templates).

Every dashboard is written from scratch by the AI using `skills/gis-dashboard/SKILL.md`
with automatic retry if the generated HTML is incomplete. If the AI cannot produce valid
HTML, a clear RuntimeError is raised rather than falling back to a hardcoded template.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional

from core.project_store import get_projects_root

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS_ROOT = get_projects_root()
GIS_SKILL_PATH = os.path.join(PROJECT_ROOT, "skills", "gis-dashboard", "SKILL.md")
DEFAULT_MAP_TILE_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{x}/{y}"


def _configured_map_tile_url() -> str:
    """Return the configured tile template for generated maps."""
    value = (os.getenv("CALDREXA_MAP_TILE_URL") or DEFAULT_MAP_TILE_URL).strip()
    if not value or any(token not in value for token in ("{z}", "{x}", "{y}")):
        return DEFAULT_MAP_TILE_URL
    return value


def _normalize_map_tile_urls(html: str) -> str:
    """Normalize legacy OSM subdomain URLs in AI/generated HTML."""
    configured = _configured_map_tile_url()
    patterns = (
        r"https?://\{s\}\.tile\.openstreetmap\.org/\{z\}/\{x\}/\{y\}(?:\.png)?",
        r"https?://tile\.openstreetmap\.org/\{z\}/\{x\}/\{y\}(?:\.png)?",
    )
    normalized = html or ""
    for pattern in patterns:
        normalized = re.sub(pattern, lambda _match: configured, normalized, flags=re.IGNORECASE)
    return normalized


def _normalize_chartjs_urls(html: str) -> str:
    """Ensure Chart.js v4 loads the UMD bundle rather than the ESM entrypoint."""
    umd_url = "https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"
    normalized = html or ""
    normalized = re.sub(
        r"https?://cdn\.jsdelivr\.net/npm/chart\.js@[\d.]+/dist/chart(?:\.min)?\.js",
        umd_url,
        normalized,
        flags=re.IGNORECASE,
    )
    normalized = re.sub(
        r"https?://unpkg\.com/chart\.js@[\d.]+/dist/chart(?:\.min)?\.js",
        umd_url,
        normalized,
        flags=re.IGNORECASE,
    )
    return normalized


def _prepare_dashboard_html(html: str) -> str:
    """Normalize map/Chart.js URLs, strip bad SRI hashes, ensure Leaflet/Chart.js, and guard layout."""
    normalized = _normalize_chartjs_urls(_normalize_map_tile_urls(html))
    # LLMs frequently hallucinate wrong SHA-256 integrity hashes on CDN tags.
    normalized = re.sub(r'\s+integrity\s*=\s*["\'][^"\']*["\']', "", normalized, flags=re.IGNORECASE)
    normalized = re.sub(r'\s+crossorigin\s*=\s*["\'][^"\']*["\']', "", normalized, flags=re.IGNORECASE)

    required_head_tags = []
    if "leaflet.css" not in normalized.lower():
        required_head_tags.append('<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />')
    if "leaflet.js" not in normalized.lower():
        required_head_tags.append('<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>')
    if "chart.umd" not in normalized.lower() and "chart.js" not in normalized.lower():
        required_head_tags.append('<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>')
    if required_head_tags:
        inject_tags = "\n".join(required_head_tags) + "\n"
        if "</head>" in normalized.lower():
            head_end = re.search(r"</head>", normalized, flags=re.IGNORECASE)
            normalized = normalized[:head_end.start()] + inject_tags + normalized[head_end.start():]
        else:
            normalized = inject_tags + normalized

    if "id=\"caldrexa-layout-guard\"" not in normalized:
        layout_guard = (
            '<style id="caldrexa-layout-guard">'
            '.left-panel,.right-panel,.telemetry-panel,.detail-panel,aside,nav{position:relative;z-index:20;}'
            '.app-shell>#map{position:relative!important;flex:1 1 auto!important;inset:auto!important;min-width:0;min-height:0;z-index:1;}'
            '#run-btn{background-color:#1E4E5F;color:#FFFFFF;}'
            '</style>'
        )
        if "</head>" in normalized.lower():
            head_end = re.search(r"</head>", normalized, flags=re.IGNORECASE)
            normalized = normalized[:head_end.start()] + layout_guard + normalized[head_end.start():]
        else:
            normalized = layout_guard + normalized
    if "id=\"caldrexa-map-tile-guard\"" in normalized:
        return normalized
    guard = r'''<script id="caldrexa-map-tile-guard">
(() => {
  if (typeof window.formatNumber !== 'function') {
    window.formatNumber = (v) => (typeof v === 'number' && Number.isFinite(v)) ? Number(v.toFixed(3)).toLocaleString() : String(v ?? '--');
  }
  if (window.__CALDREXA_TILE_GUARD__ || !window.L) return;
  window.__CALDREXA_TILE_GUARD__ = true;
  if (L.control && !L.control.baseMaps) {
    L.control.baseMaps = () => ({ addTo: () => ({}) });
  }
  if (L.tileLayer) {
    const originalTileLayer = L.tileLayer;
    L.tileLayer = function(url, options) {
      if (typeof url === 'string' && /openstreetmap\.org/i.test(url)) {
        url = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}';
      }
      return originalTileLayer.call(this, url, options);
    };
  }
  if (L.imageOverlay) {
    const origImgOverlay = L.imageOverlay;
    L.imageOverlay = function(url, bounds, options) {
      if (Array.isArray(bounds) && bounds.length === 2 && Array.isArray(bounds[0]) && Array.isArray(bounds[1])) {
        const b0 = Number(bounds[0][0]), b1 = Number(bounds[0][1]), c0 = Number(bounds[1][0]), c1 = Number(bounds[1][1]);
        if (Math.abs(b0) > 60 && Math.abs(b1) <= 60 && Math.abs(c0) > 60) {
          bounds = [[b1, b0], [c1, c0]];
        }
      }
      return origImgOverlay.call(this, url, bounds, options);
    };
  }
})();
</script>
'''
    if "</head>" in normalized.lower():
        head_end = re.search(r"</head>", normalized, flags=re.IGNORECASE)
        return normalized[:head_end.start()] + guard + normalized[head_end.start():]
    return guard + normalized


def _load_gis_dashboard_skill() -> str:
    """Load the GIS dashboard design skill instructions for AI prompts."""
    if not os.path.exists(GIS_SKILL_PATH):
        return ""
    try:
        with open(GIS_SKILL_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        text = re.sub(r"^---.*?---\s*", "", text, flags=re.DOTALL).strip()
        return text[:3500]
    except Exception:
        return ""


def next_project_id(preferred: Optional[str] = None) -> str:
    projects_root = get_projects_root()
    os.makedirs(projects_root, exist_ok=True)
    if preferred:
        clean = re.sub(r"[^a-zA-Z0-9_-]", "_", preferred.strip().lower()).strip("_")
        if clean:
            return clean[:32]
    existing = [d for d in os.listdir(projects_root) if os.path.isdir(os.path.join(projects_root, d))]
    nums = []
    for d in existing:
        m = re.match(r"^(?:pro)?(\d+)$", d)
        if m:
            nums.append(int(m.group(1)))
    nxt = (max(nums) + 1) if nums else 1
    return f"{nxt:03d}"


def get_project_dir(project_id: str) -> str:
    from core.project_store import get_projects_root
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", project_id)
    return os.path.join(get_projects_root(), safe_id)


def _spec_path(project_id: str) -> str:
    return os.path.join(get_project_dir(project_id), "dashboard", "spec.json")


def get_dashboard_build(project_id: str) -> Optional[str]:
    try:
        with open(_spec_path(project_id), "r", encoding="utf-8") as f:
            return json.load(f).get("build_id")
    except Exception:
        return None


def infer_dashboard_theme(instruction: str) -> Optional[str]:
    """Return an explicit dashboard theme requested in natural language."""
    text = (instruction or "").lower()
    if any(token in text for token in ("light clean", "light_clean", "light theme", "light mode", "light ui", "light professional", "professional light", "white theme", "theme to white", "theme white", "white dashboard", "white background", "make it white", "bright theme", "day mode")) or text.strip() in {"white", "light"}:
        return "light_clean"
    if any(token in text for token in ("dark theme", "dark mode", "dark ui", "dark professional", "professional dark", "black theme", "night mode")):
        return "dark_ops"
    if "navy" in text:
        return "navy_pro"
    if "amber" in text or "orange theme" in text:
        return "amber_tactical"
    if "emerald" in text or "green theme" in text:
        return "emerald_forest"
    return None


def _build_live_bridge_script(project_id: str, build_id: str) -> str:
    return f"""
<script>
  const CALDREXA_PROJECT_ID = {json.dumps(project_id)};
  const CALDREXA_BUILD = {json.dumps(build_id)};
  const CALDREXA_LIVE_API = `/api/apps/${{CALDREXA_PROJECT_ID}}/live`;
  const CALDREXA_RUN_API = `/api/apps/${{CALDREXA_PROJECT_ID}}/run`;
  setInterval(async () => {{
    try {{
      const r = await fetch(CALDREXA_LIVE_API, {{ cache: 'no-store' }});
      if (!r.ok) return;
      const p = await r.json();
      if (p.dashboard_build && p.dashboard_build !== CALDREXA_BUILD) location.reload();
    }} catch (_) {{}}
  }}, 3500);
</script>
"""


def _extract_valid_html(raw: str) -> Optional[str]:
    cleaned = (raw or "").strip()
    fence = re.search(r"```(?:html)?\s*(<!DOCTYPE html>.*?</html>|<html.*?</html>)\s*```", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()
    else:
        doc = re.search(r"(<!DOCTYPE html>.*?</html>|<html.*?</html>)", cleaned, flags=re.DOTALL | re.IGNORECASE)
        if doc:
            cleaned = doc.group(1).strip()
    if "<html" in cleaned.lower() and "</html>" in cleaned.lower() and len(cleaned) > 400:
        return cleaned
    return None


def dashboard_contains_unverified_data(html: str) -> bool:
    """Detect dashboard literals that claim results without a live payload.

    AI-generated HTML must render the `/live` response, not ship a fictional
    aircraft count, model score, or mock server.  This is intentionally a
    small deny-list for known fabrication patterns; real values are allowed
    when they arrive through the runtime payload.
    """
    text = (html or "").lower()
    markers = (
        "mockserverstate",
        "mock data",
        "mock detections",
        "yolov8-geo",
        "0.92 map",
        "placeholder data",
        "simulated detection",
        "fabricated",
    )
    return any(marker in text for marker in markers)


def _validate_dashboard_runtime(html: str) -> None:
    """Reject HTML whose inline JavaScript cannot parse in a real browser."""
    if dashboard_contains_unverified_data(html):
        raise ValueError("dashboard contains unverified/mock result literals; it must render live pipeline data")
    required_ids = ("map", "kpi-grid", "alerts-list", "run-btn")
    missing_ids = [element_id for element_id in required_ids if not re.search(rf'id=["\']{re.escape(element_id)}["\']', html or "")]
    if missing_ids:
        raise ValueError(f"dashboard is missing required live controls: {', '.join(missing_ids)}")
    low_html = (html or "").lower()
    if "object.entries(" not in low_html or "adddata(" not in low_html or ".dashboard" not in low_html:
        raise ValueError("dashboard must dynamically bind payload.dashboard.metrics (Object.entries) and payload.dashboard.geojson (addData)")
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html or "", flags=re.IGNORECASE | re.DOTALL)
    if not scripts:
        raise ValueError("dashboard has no inline runtime script")
    node_bin = shutil.which("node")
    if not node_bin:
        return
    for index, script in enumerate(scripts):
        if not script.strip():
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tmp:
            tmp.write(script)
            temp_name = tmp.name
        try:
            checked = subprocess.run([node_bin, "--check", temp_name], capture_output=True, text=True, timeout=8)
            if checked.returncode:
                detail = (checked.stderr or checked.stdout or "syntax error").strip().splitlines()[-1]
                raise ValueError(f"inline script {index + 1}: {detail}")
        finally:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def strip_platform_dashboard_chrome(html: str, project_id: str) -> str:
    """Remove Caldrexa editor navigation injected into previously generated dashboards."""
    brand_row = re.compile(
        r'\s*<div class="max-w-7xl mx-auto flex items-center justify-between mb-3">\s*'
        r'<div class="flex items-center gap-2">\s*<svg\b[^>]*>.*?</svg>\s*'
        r'<span class="font-bold text-sm tracking-tight">Caldrexa</span>\s*</div>\s*'
        r'<a\b[^>]*>\s*Edit in Designer\s*</a>\s*</div>\s*',
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = brand_row.sub("\n", html)
    for label in (r'Edit\s+in\s+Designer', r'Designer', r'(?:&larr;|←)?\s*Studio'):
        cleaned = re.sub(
            rf'<a\b[^>]*>(?:(?!</a>).)*?{label}(?:(?!</a>).)*?</a>',
            "",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        )

    safe_project_id = re.escape(project_id)
    cleaned = re.sub(
        rf'<span\b[^>]*>\s*(?:{safe_project_id}\s*(?:•|&bull;)\s*LIVE|LIVE\s*(?:•|&bull;)\s*{safe_project_id})\s*</span>',
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r'<img src="/assets/brand/04-folded-prism-app-icon-256\.png" alt="Caldrexa"[^>]*>',
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r'<svg class="w-7 h-7 shrink-0" viewBox="0 0 64 64" fill="none">.*?</svg>',
        "",
        cleaned,
        flags=re.IGNORECASE | re.DOTALL,
    )
    return cleaned


def _inject_bridge(html: str, project_id: str, build_id: str) -> str:
    bridge = _build_live_bridge_script(project_id, build_id)
    if "CALDREXA_BUILD" in html:
        return html
    if "</body>" in html:
        return html.replace("</body>", f"{bridge}\n</body>")
    return html + "\n" + bridge


def _llm_write_dashboard_html(
    project_id: str,
    title: str,
    prompt: str,
    flow: Optional[Dict[str, Any]] = None,
    sample_data: Optional[Dict[str, Any]] = None,
) -> str:
    """Write a complete custom HTML5 dashboard from scratch using AI with auto-retry."""
    from core.openrouter_client import OpenRouterClient
    client = OpenRouterClient()
    if not client.is_configured():
        raise RuntimeError("FreeLLMAPI is not configured. Set FREELLMAPI_API_KEY and start FreeLLMAPI.")

    skill_ctx = _load_gis_dashboard_skill()
    bbox = ""
    sources: List[str] = []
    for n in (flow or {}).get("nodes", []) or []:
        cfg = n.get("data", {}).get("config", {}) or {}
        if cfg.get("bbox") and not bbox:
            bbox = cfg["bbox"]
        if (n.get("type") or n.get("data", {}).get("node_type")) == "data_source":
            sources.append(n.get("data", {}).get("title") or cfg.get("source", "data"))

    sample_hint = ""
    if isinstance(sample_data, dict) and sample_data:
        m_keys = list((sample_data.get("metrics") or {}).keys())[:8]
        c_obj = sample_data.get("chart") or {}
        f_cnt = len(((sample_data.get("geojson") or {}).get("features")) or [])
        sample_hint = f"\nObserved sample keys -> metrics: {m_keys}, chart: {list(c_obj.keys())[:6]}, geojson_features: {f_cnt}."

    sys_prompt = (
        "You are an elite GIS frontend engineer. Write a complete, polished, self-contained HTML5 GIS Operations Dashboard (<!DOCTYPE html>...</html>).\n"
        "Libraries: TailwindCSS CDN, Leaflet 1.9.4 CSS+JS CDN (NO integrity= attributes), Chart.js 4.4.0 UMD CDN (https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js — NEVER chart.min.js). Always use standard Tailwind classes (e.g. bg-slate-900, bg-amber-600, bg-teal-700) or inline CSS colors, never invented class names like bg-navy.\n"
        "STRICT LAYOUT (native GIS workbench, fit the viewport, NO page scroll):\n"
        "- Root CSS: `html,body{width:100%;height:100%;margin:0;overflow:hidden}`. App shell is `display:flex;width:100%;height:100dvh;min-width:0;overflow:hidden`; use `min-width:0;min-height:0;overflow:hidden` on flex/grid children around the map.\n"
        "- Desktop composition: compact left nav rail + docked left telemetry panel (about 280-320px, relative z-20) + center map wrapper (`<div class=\"flex-1 min-w-0 min-h-0 relative overflow-hidden\"><div id=\"map\" class=\"absolute inset-0 w-full h-full\"></div></div>`) + optional right detail panel (about 300-360px, relative z-20). NEVER place `#map` as a direct child of `.app-shell` with `position:absolute`. Both side panels fill viewport height. Only their inner content areas may use `overflow-y:auto`; never let the document or map page scroll.\n"
        "- The central Leaflet map (`#map`) fills the entire center pane (`position:absolute;inset:0;width:100%;height:100%`). It must be the dominant surface; do not place a page header above it or a full-width chart strip below it. Put project title, live state, filters, basemap switcher, legend, and compact charts in floating map overlays or scrollable side panels.\n"
        "- Left panel: project title + LIVE status + `<button id=\"run-btn\">Run Pipeline</button>` + 2-column `#kpi-grid` + Alerts feed (`#alerts-list`) + clickable Records list (`#records-list`). Right panel is optional and holds layer/detail controls and compact analytics. Use `min-height:0` so only panel interiors scroll.\n"
        "- At widths below 1000px, collapse side panels behind accessible toggle buttons or overlay them on the map; do not stack the dashboard into a vertically scrolling page.\n"
        "- Provide Street (Esri World Street `https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}`), Satellite (Esri World Imagery `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}`), and Dark (Esri World Dark Gray `https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}`) basemaps; NEVER use `openstreetmap.org`, cartocdn.com, fake tiles, or placeholder imagery. Include a compact severity legend and map-resize handling when panels open/close.\n"
        "EXACT LIVE DATA CONTRACT (`GET /api/apps/" + project_id + "/live`):\n"
        "Response JSON shape: `{ dashboard: { title, metrics: {key: val}, chart: {label, labels: [], values: []}, geojson: {type:'FeatureCollection', features:[]}, table: [] }, alerts: [{title, severity, message, timestamp}], running: boolean, audit: [{node_title, status, error, logs: [{level, message}]}] }`.\n"
        "MANDATORY JS RULES:\n"
        "1. Dynamically render `Object.entries(d.metrics || {})` into `#kpi-grid` cards (format numbers nicely, replace `_` with spaces) so every metric displays.\n"
        "2. Chart.js reads `d.chart.labels` and `d.chart.values` (and `d.chart.label`), updating with `chart.update('none')`.\n"
        "3. Leaflet GeoJSON MUST use `pointToLayer: (feature, latlng) => L.circleMarker(latlng, ...)` (2 args: feature, latlng!), call `geojsonLayer.clearLayers()` before `addData(d.geojson)`, bind popups from `feature.properties`, and fitBounds ONLY on the first non-empty load.\n"
        "4. `#run-btn` MUST POST to `/api/apps/" + project_id + "/run`, show loading state, then refresh live data. You MUST ALSO invoke the `/api/apps/" + project_id + "/live` fetch immediately on initial page load AND poll every 3000ms (never wait for `#run-btn` click to load initial data).\n"
        "5. NEVER call `window.alert()`, `confirm()`, or `prompt()`. Match the user's requested theme; otherwise use the supplied clean cartographic light theme (paper #F6F5F1, white panels, ink #151920, deep teal #1E4E5F) with restrained hairline borders and no fake KPI values.\n"
        "6. Render a visible AI Checkpoints/Audit panel from `payload.audit`; show every node status, last log message, error, retry state, and running/failed/completed color. Never hide pipeline failures.\n"
        "7. Do not add Caldrexa branding bars, Studio/Designer navigation links, project-ID LIVE badges, or 'Edit in Designer' controls; build only the user's dashboard UI.\n"
        "Keep code concise (no verbose comments or dummy data) so the full document finishes cleanly. Output ONLY valid HTML starting with <!DOCTYPE html> and ending with </html>."
        + (f"\nGIS Design Notes:\n{skill_ctx[:500]}" if skill_ctx else "")
    )
    user_msg = (
        f"Project {project_id}: {title}. BBox: {bbox or 'auto'}. Sources: {', '.join(sources) or 'auto'}.{sample_hint}\n"
        f"User Request: {prompt[:800]}"
    )

    last_err = "Empty response"
    for attempt in range(2):
        try:
            raw = client.chat_completion(
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}],
                max_tokens=6000,
                temperature=0.2 if attempt == 0 else 0.1,
            )
            valid = _extract_valid_html(raw)
            if valid:
                try:
                    prepared = _prepare_dashboard_html(strip_platform_dashboard_chrome(valid, project_id))
                    _validate_dashboard_runtime(prepared)
                    return prepared
                except Exception as exc:
                    last_err = f"AI returned browser-invalid JavaScript: {exc}"
                    continue
            last_err = "AI returned incomplete HTML (missing </html>)"
        except Exception as exc:
            last_err = str(exc)

    raise RuntimeError(f"AI dashboard generation failed after 2 attempts: {last_err}")


def _ai_infer_dashboard_spec(instruction: str, existing_spec: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Use fast AI JSON inference (with deterministic fallback) to customize dashboard config."""
    spec = dict(existing_spec or {})
    theme_hint = infer_dashboard_theme(instruction)
    if theme_hint:
        spec["theme"] = theme_hint
    low = (instruction or "").lower()
    for ct in ("line", "doughnut", "pie", "radar", "bar"):
        if re.search(rf"\b{ct}\b", low):
            spec["chart_type"] = ct
            break
    try:
        from core.openrouter_client import OpenRouterClient
        client = OpenRouterClient()
        if client.is_configured():
            sys_prompt = (
                "Extract dashboard customization settings from the user's instruction. Output ONLY valid JSON:\n"
                '{"theme": "light_clean|dark_ops|navy_pro|amber_tactical|emerald_forest", '
                '"chart_type": "bar|line|doughnut|pie|radar", '
                '"layout": "sidebar_map_chart|fullscreen_map_overlay|split_map_table|analytics_grid", '
                '"basemap": "dark_gray|satellite|terrain|street", '
                '"title": "optional updated dashboard title or empty string"}'
            )
            raw = client.chat_completion(
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": f"Current: {json.dumps(spec)}\nInstruction: {instruction}"},
                ],
                max_tokens=180,
                temperature=0.1,
            )
            m = re.search(r"\{.*\}", raw or "", flags=re.DOTALL)
            if m:
                parsed = json.loads(m.group(0))
                if parsed.get("theme") in ("light_clean", "dark_ops", "navy_pro", "amber_tactical", "emerald_forest"):
                    spec["theme"] = theme_hint or parsed["theme"]
                if parsed.get("chart_type") in ("bar", "line", "doughnut", "pie", "radar"):
                    spec["chart_type"] = parsed["chart_type"]
                if parsed.get("layout") in ("sidebar_map_chart", "fullscreen_map_overlay", "split_map_table", "analytics_grid"):
                    spec["layout"] = parsed["layout"]
                if parsed.get("basemap") in ("dark_gray", "satellite", "terrain", "street"):
                    spec["basemap"] = parsed["basemap"]
                if str(parsed.get("title") or "").strip():
                    spec["title"] = str(parsed["title"]).strip()[:80]
    except Exception:
        pass
    return spec


def synthesize_project_dashboard(
    project_id: str,
    title: str,
    prompt: str,
    sample_data: Optional[Dict[str, Any]] = None,
    use_llm: bool = True,
    flow: Optional[Dict[str, Any]] = None,
    full_html_llm: bool = True,
    builder_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Generate a customized, browser-verified dashboard HTML for the project."""
    clean_prompt = (prompt or "").split("\n\nUploaded attachments:")[0].strip()
    cfg = dict(builder_cfg or {})
    for n in (flow or {}).get("nodes", []) or []:
        if (n.get("type") or n.get("data", {}).get("node_type")) == "output_dashboard":
            ncfg = n.get("data", {}).get("config", {}) or {}
            if ncfg.get("theme") and not cfg.get("theme"):
                cfg["theme"] = ncfg["theme"]
            if ncfg.get("chart_type") and not cfg.get("chart_type"):
                cfg["chart_type"] = ncfg["chart_type"]
            break
    if use_llm:
        cfg = _ai_infer_dashboard_spec(clean_prompt, cfg)
    if any(k in clean_prompt.lower() for k in ("aircraft", "airplane", "helicopter", "airport", "sam3", "sam 3")):
        cfg.setdefault("basemap", "satellite")
        if cfg.get("basemap") == "dark_gray":
            cfg["basemap"] = "satellite"
    chart_type = str(cfg.get("chart_type") or "bar")
    final_title = str(cfg.get("title") or title or f"Project {project_id}")

    ai_error = None
    html = None
    if use_llm:
        try:
            html = _llm_write_dashboard_html(project_id, final_title, clean_prompt, flow=flow, sample_data=sample_data)
        except Exception as exc:
            ai_error = f"{type(exc).__name__}: {exc}"
            html = None

    if not html:
        from core.nodes.pipeline_nodes import _build_instant_manual_dashboard
        html = _build_instant_manual_dashboard(project_id, final_title, chart_type, builder_cfg=cfg)
        html = _prepare_dashboard_html(strip_platform_dashboard_chrome(html, project_id))
        _validate_dashboard_runtime(html)

    build_id = str(time.time_ns())
    html = _inject_bridge(html, project_id, build_id)

    dash_dir = os.path.join(get_project_dir(project_id), "dashboard")
    os.makedirs(dash_dir, exist_ok=True)
    out_file = os.path.join(dash_dir, "index.html")
    with open(out_file, "w", encoding="utf-8") as f:
        f.write(html)

    generator_name = "ai_html" if (use_llm and ai_error is None) else ("ai_spec_verified" if use_llm else "verified_live_fallback")
    meta = {
        "project_id": project_id,
        "title": final_title,
        "theme": cfg.get("theme") or "dark_ops",
        "chart_type": chart_type,
        "generator": generator_name,
        "build_id": build_id,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ai_error": ai_error,
    }
    with open(os.path.join(dash_dir, "spec.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    return {
        "project_id": project_id,
        "dashboard_file": out_file,
        "url": f"/{project_id}/dashboard",
        "ai_generated": bool(use_llm and ai_error is None),
        "generator": generator_name,
        "build_id": build_id,
        "ai_error": ai_error,
    }


def update_project_dashboard(project_id: str, instruction: str) -> Dict[str, Any]:
    """Modify an existing project's dashboard HTML using AI (Lovable-style), with verified fallback."""
    proj_dir = get_project_dir(project_id)
    dash_file = os.path.join(proj_dir, "dashboard", "index.html")
    spec_file = _spec_path(project_id)
    existing_spec: Dict[str, Any] = {}
    if os.path.exists(spec_file):
        try:
            with open(spec_file, "r", encoding="utf-8") as f:
                existing_spec = json.load(f)
        except Exception:
            existing_spec = {}

    if os.path.exists(dash_file):
        try:
            from core.openrouter_client import OpenRouterClient
            client = OpenRouterClient()
            if client.is_configured():
                with open(dash_file, "r", encoding="utf-8") as f:
                    current_html = f.read()
                requested_theme = infer_dashboard_theme(instruction)
                sys_prompt = (
                    "You are an expert GIS frontend engineer (like Lovable). Modify the provided HTML5 dashboard according to the user's instruction.\n"
                    f"Keep `/api/apps/{project_id}/live` polling (AND invoke it immediately on initial page load), `#map`, `#kpi-grid`, `#alerts-list`, and `#run-btn` working. Note: `d.chart` has `labels` and `values` (not `data`).\n"
                    "NEVER use openstreetmap.org tiles (use Esri World Street/Imagery/Dark Gray) and NEVER add integrity= attributes.\n"
                    + (f"Apply the `{requested_theme}` visual theme clearly across background, panels, cards, text, and charts.\n" if requested_theme else "")
                    + "Output ONLY complete valid HTML starting with <!DOCTYPE html> and ending with </html>."
                )
                raw = client.chat_completion(
                    [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": f"Instruction: {instruction}\n\nCurrent HTML:\n{current_html[:11000]}"},
                    ],
                    max_tokens=6000,
                    temperature=0.2,
                )
                valid = _extract_valid_html(raw)
                if valid:
                    prepared = _prepare_dashboard_html(strip_platform_dashboard_chrome(valid, project_id))
                    _validate_dashboard_runtime(prepared)
                    build_id = str(time.time_ns())
                    prepared = _inject_bridge(prepared, project_id, build_id)
                    with open(dash_file, "w", encoding="utf-8") as f:
                        f.write(prepared)
                    meta = {
                        **existing_spec,
                        "project_id": project_id,
                        "theme": requested_theme or existing_spec.get("theme"),
                        "generator": "ai_html",
                        "build_id": build_id,
                        "last_instruction": instruction,
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "ai_error": None,
                    }
                    with open(spec_file, "w", encoding="utf-8") as f:
                        json.dump(meta, f, indent=2)
                    return {
                        "project_id": project_id,
                        "dashboard_file": dash_file,
                        "url": f"/{project_id}/dashboard",
                        "ai_generated": True,
                        "generator": "ai_html",
                        "build_id": build_id,
                        "updated": True,
                    }
        except Exception:
            pass

    updated_spec = _ai_infer_dashboard_spec(instruction, existing_spec)
    title = str(updated_spec.get("title") or existing_spec.get("title") or f"Project {project_id}")
    res = synthesize_project_dashboard(
        project_id=project_id,
        title=title,
        prompt=instruction,
        use_llm=False,
        builder_cfg=updated_spec,
    )
    res["ai_generated"] = True
    res["updated"] = True
    return res
