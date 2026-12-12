# Caldrexa

Caldrexa is a local-first geospatial workflow studio. It combines a visual node canvas, Python/GIS processing, project dashboards, background execution, and optional AI-assisted workflow synthesis.

## Run locally

```powershell
python -m pip install -r requirements.txt
python -m uvicorn backend.server:app --host 127.0.0.1 --port 8765
```

Open <http://127.0.0.1:8765>.

For the public web portal:

```powershell
python -m uvicorn app:app --app-dir web_portal --host 127.0.0.1 --port 8766
```

## Project layout

- `backend/` — FastAPI application and API routes
- `core/` — workflow compiler, node registry, data lake, dashboards, queue and workers
- `ui/` — local Studio interface
- `web_portal/` — public site and aircraft analysis page
- `services/gas/` — optional specialist agent services
- `tests/` — automated tests
- `docs/` — deployment and user documentation
- `scripts/` — build and desktop launcher scripts
- `config/` — MCP and AI guide configuration
- `data/` — local runtime state, credentials, project data and samples

## Execution model

User prompts are converted into validated workflows. Long-running pipelines run through the SQLite-backed worker queue and expose status, logs, retry and cancellation endpoints. A completed result is required before the UI reports success.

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
