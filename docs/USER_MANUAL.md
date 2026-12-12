<!-- Copyright (c) 2026 Caldrexa. All rights reserved. -->
# Caldrexa Studio — Documentation & User Manual

Caldrexa is a visual automation studio for Data, Geospatial (GIS), Python compute, and AI agents. Build multi-step DAG pipelines on one canvas, run custom Python or LLM nodes, and publish live 12-column dashboards.

Interactive web manual: `/manual` (or `/guide`)

---

## 1. 5-Minute Quick Start

1. **Open a Project:** Navigate to `/001` (or create any project ID such as `/my_pipeline`).
2. **Add Nodes:** Drag or click nodes from the left sidebar onto the canvas.
3. **Connect Edges:** Drag from a node's right output port to the next node's left input port.
4. **Configure Nodes:** Select any node to configure its data source, Python script, AI prompt, or alert threshold.
5. **Execute Pipeline:** Click **EXECUTE** in the top bar to run the DAG on the background worker and inspect live per-node status, logs, and previews.
6. **Design & Publish Dashboard:** Click **DESIGNER** (`/<project_id>/designer`) to arrange widgets, then click **PUBLISH & OPEN** to view `/<project_id>/dashboard`.

---

## 2. Core Node Types

| Node Type | Category | Purpose |
|---|---|---|
| `trigger` | Control | Starts workflows manually, via webhook (`POST /api/webhooks/{flow_name}`), or on a schedule (`every_1_min`, `every_5_min`, `hourly`, `daily`). |
| `condition_if` | Control | Evaluates boolean conditions on upstream payloads to route execution along matching branches. |
| `wait` | Control | Pause durably for a timer, then continue automatically. |
| `data_source` | Data | Fetches live feeds (Open-Meteo weather, USGS earthquakes, Planetary Computer STAC, NASA EONET, OpenStreetMap). |
| `http_request` / `api_request` | Data | First-class universal API node: call REST APIs/webhooks with method, headers, query params, JSON body, retries, bounded responses, and secret-backed auth. Insert it anywhere in a DAG and connect its result to any node. |
| `data_storage` | Storage | Persists GeoJSON/JSON records locally and deduplicates via `dedup_key`. |
| `supabase_database` | Cloud Data | Runs the AI-written SQL through the Supabase Management API using locally saved protected credentials. |
| `python_process` | Compute | Executes `def run(inputs, config, ctx):` with NumPy, Pandas, ML/physics models, and upstream outputs. |
| `ai_prompt` | AI | Sends prompts and upstream context to the configured local FreeLLMAPI gateway. |
| `output_dashboard` | Output | Updates `live_data.json` and renders `/<project_id>/dashboard` while preserving Visual Designer layouts. |
| `output_dashboard` | Cloud Output | Renders the current dashboard; use the top-level Publish action for the complete Render runtime. |
| `alert` | Alert | Evaluates metric thresholds (`>=`, `>`, `<`, `==`) and dispatches Desktop, Email, Telegram, or Webhook alerts. |

---

## 3. Writing Python Nodes (`python_process`)

Every `python_process` node implements `run(inputs, config, ctx)`:

```python
def run(inputs, config, ctx):
    upstream = inputs.get("_upstream", {})
    weather = upstream.get("n_wx", {}).get("result", {})

    ctx.log("Running geospatial + AI compute...")

    rows = [
        {"Location": "Site A", "Risk": 0.15},
        {"Location": "Site B", "Risk": 0.42},
    ]

    return {
        "outputs": {
            "result": {
                "geojson": {"type": "FeatureCollection", "features": []},
                "chart_type": "bar",
                "chart": {
                    "label": "Risk Score",
                    "labels": ["Site A", "Site B"],
                    "values": [0.15, 0.42],
                },
                "table": rows,
                "metrics": {"max_risk": 0.42, "sites": 2},
            }
        },
        "metrics": {"max_risk": 0.42},
        "summary": "Processed 2 sites (max=0.42)",
    }
```

### Rules
- Always return `"outputs": {"result": ...}` so downstream nodes and `output_dashboard` receive `geojson`, `chart`, `table`, and `metrics`.
- Read multi-branch upstream outputs via `inputs["_upstream"][source_node_id]["result"]`.
- Stream live execution logs to the UI with `ctx.log("...")`.

---

## 4. Visual Designer & Live Dashboards

- **Route:** `/<project_id>/designer`
- **Viewport Preview:** Toggle `PC (1280px)`, Tablet, and Mobile previews in the toolbar.
- **Visual Mode:** Drag and resize 12-column widgets (Header Banner, KPI Metric Card, Interactive Map, Chart Widget, Records Table, Live Alerts Feed, Run Pipeline Button).
- **Code Mode:** Edit HTML, CSS, and JavaScript directly for custom layouts.
- **Data Binding:** KPI cards bind to `metrics` keys, Map binds to `geojson`, Chart binds to `chart`, and Table binds to `table`.
- **Safe Updates:** Automated runs update `live_data.json` without overwriting your published Visual Designer layout.

---

## 5. Schedules, Alerts & Secrets Vault

- **Automated Schedules:** Configure `every_1_min`, `every_5_min`, `hourly`, or `daily` on a `trigger` node; the background daemon runs the DAG and updates `/<project_id>/dashboard`.
- **Secrets Vault:** Store the FreeLLMAPI key, Telegram bot tokens, SMTP credentials, and webhook URLs via the top bar **SECRETS** button (`/api/secrets`).

## 6. Local GIS File Support

The `Local Data & Raster` node reads GeoJSON directly. Shapefiles, GeoPackages, and KML use Pyogrio/GDAL; GeoTIFF and other rasters use Rasterio.

- **Source installation:** install all supported libraries with `python -m pip install -r requirements.txt`. To install only the vector reader, use `python -m pip install pyogrio geopandas`.
- **Standalone Windows app:** use a build that bundles Pyogrio and its GDAL DLLs. Installing packages into a separate system Python does not modify an already-built standalone executable.
- If a vector file still fails, confirm that a shapefile includes its `.shp`, `.shx`, `.dbf`, and `.prj` companions, or use a `.zip` containing those files.

The **Geospatial & AI Python** node also has a PyPI package installer. Enter one package name or version requirement (for example, `pyogrio>=0.9.0`) and select **Install**; live pip output is shown in the node's **Logs** tab. The installer accepts localhost requests only. Source installs use the active Python environment. Standalone installs use a matching external Python and the app's local package directory. Only use packages you trust: installation can execute third-party code.

---

## 7. Reference Pipeline: `glof_chandra`

- **Canvas:** `/glof_chandra`
- **Live Dashboard:** `/glof_chandra/dashboard`
- **Structure:** 1 Trigger + 3 Live Feeds (`n_dem`, `n_wx`, `n_seis`) + 16 Feature Nodes (`x1`..`x16`) + `bnn_infer` -> `sim_breach` -> `pgnn_surrogate` -> `auto_analysis` -> `n5` Dashboard & `n6` Alert.

---

## 8. Key REST API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/health` | Check backend server health |
| `POST` | `/api/workflows/plan` | Validate a graph and return its versioned, itemized execution plan without running it |
| `POST` | `/api/jobs/run-pipeline` | Queue a Caldrexa or n8n-shaped graph (`nodes` + `edges` or `connections`) |
| `GET` | `/api/projects/{id}/flow` | Load project nodes, edges, and schedule |
| `POST` | `/api/projects/{id}/flow` | Save workflow DAG |
| `POST` | `/api/apps/{id}/run` | Queue full pipeline execution (returns `run_id`) |
| `GET` | `/api/jobs/run/{run_id}` | Inspect per-node status, logs, metrics, and errors |
| `POST` | `/api/python-packages/install` | Install one PyPI package in the local Python environment |
| `GET` | `/api/python-packages/install/{install_id}` | Poll package installation status and terminal output |
| `GET` | `/api/apps/{id}/live` | Fetch latest live dashboard snapshot and alerts |
| `POST` | `/api/projects/{id}/designer/publish` | Publish Visual Designer layout to `/{id}/dashboard` |
| `POST` | `/api/cloud/deploy/one-click` | Provision the Render web service and GIS worker using Supabase-backed cloud settings |
| `POST` | `/api/webhooks/{flow_name}` | Trigger a workflow externally via webhook |
| `GET` | `/api/secrets` | List stored secret keys |

### n8n-shaped graph input

The queue accepts the usual Caldrexa `edges` array and also n8n's named
`connections` object. Imported node types such as
`n8n-nodes-base.manualTrigger`, `n8n-nodes-base.httpRequest`, and
`n8n-nodes-base.code` are normalized to the corresponding registered Caldrexa
nodes. Node results retain legacy `outputs` and additionally expose `items`,
`itemsByOutput`, and `executionData` (attempt, item count, duration, and ports).
This is a compatibility layer for the execution contract; unsupported
integrations are reported by the plan endpoint instead of being faked.

`wait` nodes return a real `waiting` execution state while the timer is active. The worker
delay wait is resumed by the worker when its timer expires; an approval wait
requires the `resume_token` returned in the authenticated run status and must
be resumed explicitly. A waiting run is never reported as completed.
