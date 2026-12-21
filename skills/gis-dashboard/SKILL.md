---
name: gis-dashboard
description: Senior GIS Operations Dashboard Design Skill for Caldrexa AI (ArcGIS / Felt / Mapbox Operations style). Enforces 100vh app-shell layout, left nav rail, docked KPI & record sidebar, dominant interactive map with floating layer switcher & legend, rich popups, and synchronized charts.
---

# Caldrexa GIS Operations Dashboard Skill

Design every dashboard as a **full-viewport (`100dvh`) GIS Operations Command Center** modeled after the supplied Caldrexa GIS reference:

## 1. Full-Viewport Map Workbench (No Page Scrolling)
- **Viewport shell:** `html, body { width:100%; height:100%; overflow:hidden }`; use a `100dvh` flex shell with `min-width:0`, `min-height:0`, and `overflow:hidden` on every layout level around the map.
- **Three-pane desktop layout:** a compact navigation rail, a docked left telemetry/control panel, a flexible center map, and an optional docked right details panel. The map is the main surface and fills all remaining viewport space edge-to-edge; do not put a page header or chart row above/below it.
- **Panel scrolling only:** long records, alerts, and controls may scroll inside their own `min-height:0; overflow-y:auto` panel. The document and map must never scroll vertically or horizontally.
- **Responsive behavior:** below tablet width, collapse or overlay the side panels with clear toggle buttons; keep the map visible and the viewport locked rather than stacking the dashboard into a long page.
- **Telemetry panel:** concise KPI tiles, domain-appropriate risk summary, filters, and clickable records/alerts. Clicking a spatial record flies to it and opens its popup.
- **Map controls:** place the project title and quiet data-freshness indicator in a compact floating map overlay. Keep basemap/layer controls at the top-right and a small severity legend at the bottom-left. Dashboards are read-only: never show Run Pipeline, queued/running/pending execution state, audit logs, node history, retries, or workflow internals.
- **Analytics:** keep compact charts inside a scrollable docked panel or collapsible overlay; never reserve a full-width bottom strip that shrinks the map.
- **Visual language:** use a restrained cartographic palette, crisp hairline borders, lightly rounded panels, readable typography, and an 8px spacing rhythm. Establish a clear hierarchy from title/live state to KPIs, map, alerts, and records. Use subtle depth only where it improves scanning; avoid oversized empty cards, decorative gradients, excessive pills, and placeholder numbers.
- **Quality bar:** every generated dashboard must include intentional loading, empty, and error states; keyboard-focusable controls; consistent headings; strong contrast; and a final visual QA pass for desktop and narrow screens. It should feel like a finished operations product, not a generic HTML scaffold.
- **Popups:** show only values from actual feature properties, with a clear title, status, and coordinates where available.

## 2. Domain-Specific Themes & Palettes
- **Reference light theme:** paper `#F6F5F1`, white surfaces, warm hairline borders, ink `#151920`, and restrained deep-teal `#1E4E5F` accents. Prefer this clean cartographic theme for environmental, GLOF, hydropower, and research dashboards unless the user asks for dark mode.
- **Dark mode when requested:** deep navy surfaces (`#0B0F17` / `#111827`) with cyan (`#06B6D4`), amber (`#F59E0B`), or ember (`#F97316`) status accents.
- **Basemaps:** offer Street (OpenStreetMap), Satellite (Esri World Imagery), and a restrained dark basemap (Esri World Dark Gray). Do not use Carto CDN tile URLs.

## 3. Mandatory Live API & Auto-Reload Contract
- Poll `GET /api/apps/{project_id}/live` every `3000ms` with `cache: 'no-store'`.
- Auto-reload if `payload.dashboard_build !== BUILD`.
- Poll `GET /api/apps/{project_id}/live` immediately on load and every `3000ms`; present only the latest outputs and user-facing alerts/records. Keep pipeline execution controls and internal run evidence outside the published dashboard.
