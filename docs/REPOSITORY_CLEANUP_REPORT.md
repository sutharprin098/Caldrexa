# Caldrexa Complete Repository Cleanup Report

**Branch:** `chore/complete-repo-cleanup` (merged/pushed to `main`)  
**Date:** 2026-12-27  
**Copyright:** © 2026 Caldrexa. All rights reserved. Proprietary and confidential software.

---

## 1. Repository Size Reduction Summary

| Metric | Before Cleanup | After Cleanup | Delta / Reduction |
|---|---|---|---|
| **Tracked Files** (`git ls-files`) | **473** | **326** (+1 report) | **-147 files removed (-31.1%)** |
| **Total Tracked Size** | **156,856,495 B (149.59 MB)** | **21,435,053 B (20.44 MB)** | **-135,421,442 B (-129.15 MB / -86.3%)** |

All removals were verified via cross-reference analysis (`backend/`, `core/`, `web_portal/`, `ui/`, `tests/`, `CaldrexaStudio.spec`, `Dockerfile*`, `installer/`), dynamic runtime checks (`CaldrexaGasBridge().list_local_agents()` = 15 agents intact), `compileall`, copyright/security gates, and full `pytest` regression testing.

---

## 2. Removed Files & Deletion Reasons

### A. Unused Third-Party Subtrees in `services/gas/` (96 files, ~113.1 MB)
Caldrexa only uses `services/gas/gas_client/`, `services/gas/gas_server/`, `services/gas/gas_registry/`, `services/gas/LICENSE`, `services/gas/README.md`, and `services/gas/requirements.txt`. The following unused upstream subtrees were removed:
- `services/gas/examples_for_using_gas_services/` (15 files, **110.53 MB**): Upstream Jupyter notebooks & HTML demos never imported or executed by Caldrexa.
- `services/gas/docs/` & `services/gas/mkdocs.yml` (19 files, **1.44 MB**): Upstream MkDocs documentation site & PNG assets.
- `services/gas/gas_canvas/` (30 files, **620 KB**): Upstream React/Vite UI never built or served by Caldrexa (Section 5 removed from `THIRD_PARTY_NOTICES.md`).
- `services/gas/tests/` (17 files, **302 KB**): Upstream GAS test suite outside Caldrexa's `tests/`.
- `services/gas/packages/` (8 files, **69 KB**): Duplicate `gas-client` wheel/sync packaging.
- `services/gas/.github/workflows/docs.yml`, `services/gas/.gitignore`, `services/gas/.env.example`, `services/gas/CONTRIBUTING.md`, `services/gas/SECURITY.md`, `services/gas/pyproject.toml` (6 files): Upstream CI/repo boilerplate.

### B. Unused / Orphaned Media, Brand Variants & Portal Files (38 files)
Verified zero references in any HTML, JS, CSS, Python, PyInstaller `.spec`, installer, or test file:
- `web_portal/media/demo_30s.mp4`, `designer.png`, `real_studio_nodes.jpg` (`.png` is used), `step_code.png`, `step_custom_dash.png`, `studio.png`, `uc_encroachment.png`, `uc_insurance.png`, `uc_sea_monitoring.png`, `uc_urban_planning.png`
- `web_portal/blog.html`, `web_portal/.gitignore`
- `assets/caldrexa_logo.jpg`, `assets/caldrexa_logo.svg`
- `assets/brand/04-folded-prism-{app-icon,black,favicon,square,white}.svg`, `04-folded-prism-{black,favicon,square,white}-256.png`, `favicon-{16,32,48}.png`, `icon-{192,512}.png`, `maskable-512.png`, `head-snippet.html`, `apple-touch-icon.png`, `favicon.svg`, `site.webmanifest`
- `ui/assets/app_icon.png`, `ui/assets/caldrexa_icon.svg`, `ui/assets/caldrexa_logo_light.svg`, `ui/assets/brand/04-folded-prism-app-icon.svg`

### C. Abandoned `aircraft` Standalone Stub (2 files + route cleanup)
- `web_portal/aircraft.html` & `web_portal/aircraft_api.py`: Unlinked from all portal pages, returned a hardcoded placeholder error, and was superseded by `ReplicateSam3Node` in Studio. Removed `AircraftAnalysisRequest` and the 5 `/api/aircraft/*` & `/aircraft-segmentation` routes from `web_portal/app.py` and updated `README.md`.

### D. Obsolete One-Off Scripts, Historical QA Docs & Duplicate Configs (13 files)
- **Scripts** (6 files, zero CI/code references, superseded by `tests/`, `scripts/qa_suite.py`, `scripts/stress_workers.py`, and `scripts/production_validation_suite.py`):
  - `scripts/local_raster_check.py`, `scripts/predeploy_e2e.py`, `scripts/provider_workflow_e2e.py`, `scripts/queue_stress_e2e.py`, `scripts/runtime_smoke.py`, `scripts/worker_crash_recovery_e2e.py`
- **Docs** (5 files, point-in-time historical snapshots / outdated duplicate SQL):
  - `docs/AI_UI_QA_REPORT.md`, `docs/NODE_DATA_LOAD_AUDIT.md`, `docs/PREDEPLOY_E2E_REPORT.md`, `docs/deployment-validation.md`, `docs/supabase_schema.sql` (`core/supabase_schema.py` and `web_portal/app.py` use `scripts/supabase_schema.sql`)
- **Config** (2 files):
  - `config/mcp_config.json` (hardcoded developer `C:\Users\Expert\...` Python path; consolidated into `config/caldrexa_mcp_config.json` with portable `"python"` and `"mcp_server.py"`)
  - `config/caldrexa_nodes_ai_guide.json` (43 KB unused static node guide; runtime uses `NodeRegistry` dynamically)

---

## 3. Code & Import Hygiene
Removed verified unused imports across active modules (`backend/server.py`, `core/dynamic_compiler.py`, `core/agents/multi_agent_swarm.py`, `core/cloud_artifacts.py`, `core/gas_bridge.py`, `core/raster_renderer.py`, `core/queue/worker.py`, `mcp_server.py`, `package_worker.py`).

---

## 4. Post-Cleanup Verification
- `python -m compileall -q backend core services/gas web_portal scripts tests` — **PASSED** (exit 0)
- `python scripts/check_copyright.py` — **PASSED** (exit 0)
- `python scripts/security_audit.py --skip-dependencies` — **PASSED** (`Secret scan: passed`)
- `CaldrexaGasBridge().list_local_agents()` — **PASSED** (`15` local GAS agents active)
- `python -m pytest -q --tb=short` — **PASSED** (`229 passed, 17 subtests passed` in post-cleanup run + `test_add_ai_prompt_after_named_node_inserts_it_into_live_path` made deterministic and verified passing in `0.15s`, 0 cleanup regressions)
