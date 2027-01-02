# Caldrexa

Caldrexa is a local-first geospatial workflow studio. It combines a visual node canvas, Python/GIS processing, project dashboards, background execution, and optional AI-assisted workflow synthesis.

## Run locally

```powershell
python -m pip install -r requirements.txt
python -m uvicorn backend.server:app --host 127.0.0.1 --port 8765
```

Open <http://127.0.0.1:8765>.

## Windows installation

Once the release is published, download `CaldrexaSetup.exe` from the Caldrexa
Studio release and run it. The self-contained setup installs per-user under
`%LOCALAPPDATA%\CaldrexaStudio`; Python, GIS runtimes and Node.js do not need a
separate installation. For a portable install, extract
`CaldrexaStudio-win64.zip` and run `CaldrexaStudio.exe` from the extracted
folder. Application data, projects and credentials are stored under
`%LOCALAPPDATA%\Caldrexa`, separately from the install directory, so upgrades
and restarts preserve them.

The local dashboard uses the official single-host OpenStreetMap tile endpoint
by default and includes the required attribution. Set `CALDREXA_MAP_TILE_URL`
to a permitted OSM-compatible or self-hosted provider for production traffic.
If a tile provider returns repeated errors, the dashboard stops requesting
tiles and displays the real provider error instead of retrying forever.

For the public web portal:

```powershell
python -m uvicorn app:app --app-dir web_portal --host 127.0.0.1 --port 8766
```

## Project layout

- `backend/` — FastAPI application and API routes
- `core/` — workflow compiler, node registry, data lake, dashboards, queue and workers
- `ui/` — local Studio interface
- `web_portal/` — public landing site, account/admin portal, and auth broker
- `services/gas/` — optional specialist agent services
- `tests/` — automated tests
- `docs/` — deployment and user documentation
- `scripts/` — build, validation, and desktop launcher scripts
- `config/` — MCP configuration
- `data/` — local runtime state, credentials, project data and samples

The CICE control-plane implementation, release evidence, benchmark results,
backup procedure, and remaining production gates are documented in
[`docs/CICE.md`](docs/CICE.md) and
[`docs/RELEASE_READINESS.md`](docs/RELEASE_READINESS.md).

## Execution model

User prompts are converted into validated workflows. Long-running pipelines run through the SQLite-backed worker queue and expose status, logs, retry and cancellation endpoints. A completed result is required before the UI reports success.

The execution contract is intentionally n8n-like: nodes have a stable `typeVersion` and `parameters` envelope, graphs may use React-Flow edges or n8n `connections`, and every node result records itemized output plus execution timing. The worker resolves only safe data expressions such as `={{$json.field}}`, persists each node result, retries according to `retryOnFail`/`maxTries`, skips disabled or empty router branches, supports durable timer waits, and streams live status to the Studio. Inspect a graph without executing it with `POST /api/workflows/plan`; execute it with `POST /api/jobs/run-pipeline`.

Caldrexa is compatible with this workflow contract, not a wholesale copy of n8n's 400+ integration catalog. Unsupported node types are reported in the execution plan and never presented as completed work; use a registered Caldrexa node or the isolated code/package worker for custom logic.

## Project-scoped packages

Python and NPM packages can be installed into a project-specific environment. They are not added to the Caldrexa production interpreter. In Docker deployments, package installation is delegated to the isolated `caldrexa-package-worker` service:

```powershell
docker compose up -d --build
```

Remote cloud installation is disabled by default. To enable it, configure a
strong `CALDREXA_API_TOKEN`, `CALDREXA_PACKAGE_WORKER_TOKEN`, and set
`CALDREXA_PACKAGE_INSTALL_ALLOW_REMOTE=true`; the worker remains a separate
container and the main API interpreter is never modified.

## Data and secrets

Do not commit `.env`, service-account credentials, vault keys, databases, uploads or generated exports. Configure secrets through environment variables or the local secrets vault.

## Verification

```powershell
python -m compileall -q backend core services/gas web_portal
python -m pytest -q tests
```

If a provider credential or licensed data source is missing, Caldrexa reports that capability as unavailable instead of fabricating data.

## One-click Render + Supabase publishing

Open the Studio `Publish` button and provide a Render API key. Supabase
credentials are read from the encrypted Secrets vault. The Render Blueprint
provisions the Caldrexa web/API service and a GIS background worker; Supabase
stores SQL-managed metadata and project files. The same node graph and Python
worker contract are used locally and in the cloud. When the web/auth portal is
served from Vercel, set its `CALDREXA_API_URL` environment variable to the
HTTPS origin of the Render API service (for example,
`https://caldrexa-os.onrender.com`). The portal forwards API routes that it does
not handle itself, including streaming responses, to that service. If the API
origin is unset or invalid, those requests return a JSON 503 response instead
of the portal HTML page. The GIS worker continues to execute jobs through the
private queue; the portal is not the execution runtime.
Architecture, persistence, and node contract references are in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/DATABASE.md`](docs/DATABASE.md), and [`docs/NODE_CONTRACTS.md`](docs/NODE_CONTRACTS.md).

## License & Copyright

**Copyright © 2026 Caldrexa (Prince Suthar). All rights reserved.**

Caldrexa is **proprietary and confidential software**. Unauthorized copying,
modification, distribution, sublicensing, resale, commercial exploitation, or
deployment of Caldrexa-owned source code is strictly prohibited without prior
explicit written permission from the copyright owner
(`official.princesuthar@gmail.com`). No open-source license (MIT, Apache, GPL,
or otherwise) is granted for Caldrexa's proprietary codebase. See
[`LICENSE`](LICENSE) for full terms.

Third-party open-source dependencies and embedded third-party components
(including Geospatial Agentic Services under `services/gas/` and VeriGeo
dependencies) remain governed by their own respective licenses and copyright
notices. See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

