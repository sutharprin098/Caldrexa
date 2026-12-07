---
name: gis-dashboard
description: Senior GIS Operations Dashboard Design Skill for Caldrexa AI (ArcGIS / Felt / Mapbox Operations style). Enforces 100vh app-shell layout, left nav rail, docked KPI & record sidebar, dominant interactive map with floating layer switcher & legend, rich popups, and synchronized charts.
---

# Caldrexa GIS Operations Dashboard Skill

Design every dashboard as a **full-viewport (`100vh`) GIS Operations Command Center** modeled after modern spatial intelligence platforms (ArcGIS Dashboards, Felt, Mapbox Studio):

## 1. Full-Viewport App-Shell Layout (No Cluttered Long Pages)
- **Root Container:** `h-screen w-screen overflow-hidden flex` — the entire dashboard fits cleanly inside the screen like a native GIS app.
- **Left Icon/Nav Rail (`56px`–`64px`):** Quick view switches (`Overview`, `Map & Layers`, `Analytics`, `Alerts`, `Table`, and `Back to Studio`).
- **Docked Telemetry Sidebar (`340px`–`380px`):**
  - **2x2 KPI Stat Grid:** Large, high-contrast numbers (`28px` bold) with concise uppercase labels (`Peak P(GLOF)`, `Mean dNBR`, `Flooded km²`, `Records`).
  - **Semi-Circle Risk Gauge** (for hazard/threshold domains like GLOF or Wildfire).
  - **Clickable Record & Alert List:** Clicking any row flies/zooms the map directly to that feature and opens its popup.
- **Dominant Interactive Map Canvas (`flex-1 relative`):**
  - **Floating Top Overlay Bar:** Project title, live sync pill, quick region/tier filter, and `Run Pipeline` button.
  - **Floating Top-Right Layer & Basemap Panel:** Switch between `Street`, `Satellite (Esri)`, and `Dark (CartoDB)` basemaps + toggle `AOI Boundary` and `Data Features` layers.
  - **Floating Bottom-Left Legend Card:** Color-coded priority/hazard tiers (`High / Critical`, `Moderate / Warning`, `Low / Watch`, `Normal`).
  - **Rich Feature Popups:** Styled cards showing key properties, coordinates, and status badge.
- **Synchronized Analytics Strip:** Compact Chart.js Bar/Line/Doughnut panel docked cleanly at the bottom of the map or right rail.

## 2. Domain-Specific Themes & Palettes
- **GLOF / Seismic / Wildfire:** Dark command-center (`#0B0F17` / `#111827`, border `#1F2937`) with Cyan (`#06B6D4`), Amber (`#F59E0B`), or Ember (`#F97316`) accents and dark CartoDB basemap by default.
- **Flood / Hydropower / Vegetation / Urban:** Clean crisp light mode (`#F8FAFC` / `#FFFFFF`, border `#E2E8F0`) with Cobalt (`#2563EB`) or Emerald (`#10B981`) accents and light Street/Terrain basemap by default.

## 3. Mandatory Live API & Auto-Reload Contract
- Poll `GET /api/apps/{project_id}/live` every `3000ms` with `cache: 'no-store'`.
- Auto-reload if `payload.dashboard_build !== BUILD`.
- Wire `Run Pipeline` to `POST /api/apps/{project_id}/run`.
