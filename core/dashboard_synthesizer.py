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
import time
from typing import Any, Dict, List, Optional

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECTS_ROOT = os.path.join(PROJECT_ROOT, "projects")
GIS_SKILL_PATH = os.path.join(PROJECT_ROOT, "skills", "gis-dashboard", "SKILL.md")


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
    os.makedirs(PROJECTS_ROOT, exist_ok=True)
    if preferred:
        clean = re.sub(r"[^a-zA-Z0-9_-]", "_", preferred.strip().lower()).strip("_")
        if clean:
            return clean[:32]
    existing = [d for d in os.listdir(PROJECTS_ROOT) if os.path.isdir(os.path.join(PROJECTS_ROOT, d))]
    nums = []
    for d in existing:
        m = re.match(r"^(?:pro)?(\d+)$", d)
        if m:
            nums.append(int(m.group(1)))
    nxt = (max(nums) + 1) if nums else 1
    return f"{nxt:03d}"


def get_project_dir(project_id: str) -> str:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", project_id)
    return os.path.join(PROJECTS_ROOT, safe_id)


def _spec_path(project_id: str) -> str:
    return os.path.join(get_project_dir(project_id), "dashboard", "spec.json")


def get_dashboard_build(project_id: str) -> Optional[str]:
    try:
        with open(_spec_path(project_id), "r", encoding="utf-8") as f:
            return json.load(f).get("build_id")
    except Exception:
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
        raise RuntimeError("No AI provider is configured. Configure OpenRouter or start Local Ollama.")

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
        "Libraries: TailwindCSS CDN, Leaflet 1.9.4 CSS+JS CDN, Chart.js 4.4.0 CDN.\n"
        "STRICT LAYOUT (100vh desktop app-shell, NO vertical page scroll):\n"
        "- Root: `flex flex-row h-screen w-screen overflow-hidden`.\n"
        "- Left Sidebar (`w-[340px] shrink-0 flex flex-col border-r overflow-y-auto p-4 gap-3`): Project title + LIVE status dot + `<button id=\"run-btn\">Run Pipeline</button>` + 2-column `#kpi-grid` + Alerts feed (`#alerts-list`) + clickable Records list (`#records-list`).\n"
        "- Right Workspace (`flex-1 flex flex-col min-w-0 h-full`): Top full-bleed `<div class=\"relative flex-1 min-h-0\"><div id=\"map\" class=\"w-full h-full\"></div>...</div>` with floating basemap switcher (Dark: Esri World Dark Gray `https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}`, Satellite: Esri World Imagery `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}`, Street: OpenStreetMap `https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png` — NEVER use cartocdn.com) and floating Legend; Bottom `<div class=\"h-52 shrink-0 border-t p-3\"><canvas id=\"main-chart\"></canvas></div>`.\n"
        "EXACT LIVE DATA CONTRACT (`GET /api/apps/" + project_id + "/live`):\n"
        "Response JSON shape: `{ dashboard: { title, metrics: {key: val}, chart: {label, labels: [], values: []}, geojson: {type:'FeatureCollection', features:[]}, table: [] }, alerts: [{title, severity, message, timestamp}], running: boolean }`.\n"
        "MANDATORY JS RULES:\n"
        "1. Dynamically render `Object.entries(d.metrics || {})` into `#kpi-grid` cards (format numbers nicely, replace `_` with spaces) so every metric displays.\n"
        "2. Chart.js reads `d.chart.labels` and `d.chart.values` (and `d.chart.label`), updating with `chart.update('none')`.\n"
        "3. Leaflet GeoJSON MUST use `pointToLayer: (feature, latlng) => L.circleMarker(latlng, ...)` (2 args: feature, latlng!), call `geojsonLayer.clearLayers()` before `addData(d.geojson)`, bind popups from `feature.properties`, and fitBounds ONLY on the first non-empty load.\n"
        "4. `#run-btn` MUST POST to `/api/apps/" + project_id + "/run`, show loading state, then refresh live data. Poll `/api/apps/" + project_id + "/live` every 3000ms.\n"
        "5. NEVER call `window.alert()`, `confirm()`, or `prompt()`. Match the theme/colors requested by the user.\n"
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
                return valid
            last_err = "AI returned incomplete HTML (missing </html>)"
        except Exception as exc:
            last_err = str(exc)

    raise RuntimeError(f"AI dashboard generation failed after 2 attempts: {last_err}")


def synthesize_project_dashboard(
    project_id: str,
    title: str,
    prompt: str,
    sample_data: Optional[Dict[str, Any]] = None,
    use_llm: bool = True,
    flow: Optional[Dict[str, Any]] = None,
    full_html_llm: bool = True,
) -> Dict[str, Any]:
    """Generate a brand-new dashboard HTML completely from AI (zero hardcoded templates)."""
    clean_prompt = (prompt or "").split("\n\nUploaded attachments:")[0].strip()
    html = _llm_write_dashboard_html(project_id, title, clean_prompt, flow=flow, sample_data=sample_data)
    build_id = str(time.time_ns())
    html = _inject_bridge(html, project_id, build_id)

    dash_dir = os.path.join(get_project_dir(project_id), "dashboard")
    os.makedirs(dash_dir, exist_ok=True)
    out_file = os.path.join(dash_dir, "index.html")
    with open(out_file, "w", encoding="utf-8") as f:
        f.write(html)

    meta = {
        "project_id": project_id,
        "title": title,
        "generator": "ai_html",
        "build_id": build_id,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(os.path.join(dash_dir, "spec.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    return {
        "project_id": project_id,
        "dashboard_file": out_file,
        "url": f"/{project_id}/dashboard",
        "ai_generated": True,
        "generator": "ai_html",
        "build_id": build_id,
    }


def update_project_dashboard(project_id: str, instruction: str) -> Dict[str, Any]:
    """Modify an existing project's dashboard HTML directly using AI with auto-retry."""
    proj_dir = get_project_dir(project_id)
    dash_file = os.path.join(proj_dir, "dashboard", "index.html")
    if not os.path.exists(dash_file):
        return synthesize_project_dashboard(project_id=project_id, title=f"Project {project_id}", prompt=instruction)

    with open(dash_file, "r", encoding="utf-8") as f:
        current_html = f.read()

    from core.openrouter_client import OpenRouterClient
    client = OpenRouterClient()
    if not client.is_configured():
        raise RuntimeError("Local Ollama is not running on 127.0.0.1:11434. Start Ollama to update dashboard.")

    sys_prompt = (
        "You are an expert GIS frontend engineer. Modify the provided HTML5 dashboard according to the user's instruction. "
        f"Keep `/api/apps/{project_id}/live` and `/api/apps/{project_id}/run` calls working. "
        "Output ONLY complete valid HTML starting with <!DOCTYPE html> and ending with </html>."
    )

    last_err = "Empty response"
    updated_html = None
    for attempt in range(2):
        try:
            raw = client.chat_completion(
                [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": f"Instruction: {instruction}\n\nCurrent HTML:\n{current_html[:10000]}"},
                ],
                max_tokens=6000,
                temperature=0.2 if attempt == 0 else 0.1,
            )
            valid = _extract_valid_html(raw)
            if valid:
                updated_html = valid
                break
            last_err = "AI returned incomplete updated HTML"
        except Exception as exc:
            last_err = str(exc)

    if not updated_html:
        raise RuntimeError(f"AI dashboard update failed after 2 attempts: {last_err}")

    build_id = str(time.time_ns())
    updated_html = _inject_bridge(updated_html, project_id, build_id)
    with open(dash_file, "w", encoding="utf-8") as f:
        f.write(updated_html)

    meta = {
        "project_id": project_id,
        "generator": "ai_html",
        "build_id": build_id,
        "last_instruction": instruction,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(_spec_path(project_id), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    return {
        "project_id": project_id,
        "dashboard_file": dash_file,
        "url": f"/{project_id}/dashboard",
        "ai_generated": True,
        "build_id": build_id,
        "updated": True,
    }
