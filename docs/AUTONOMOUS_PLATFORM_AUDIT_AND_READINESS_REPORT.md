# Caldrexa Autonomous Geospatial Platform — Audit & Production Readiness Report

**Branch:** `feat/autonomous-geospatial-platform` (branched from `main` at `2cf937d`)  
**Date:** 2026-12-27  
**Copyright:** © 2026 Caldrexa. All rights reserved. Proprietary and confidential software.

---

## 1. Executive Summary

Caldrexa has been refactored from a partially template-driven workflow studio into a modular, autonomous geospatial AI platform combining:

1. **Antigravity-style task autonomy** (`core/autonomous_engine.py`, `core/agent_tools.py`): intent understanding, dynamic planning, tool & STAC/API discovery, isolated Python execution, VeriGeo scientific verification, bounded self-repair, Playwright browser verification, and persistent FTS5/episodic memory.
2. **Lovable-style surgical conversational editing & versioning** (`core/surgical_editor.py`, `core/version_store.py`): minimal graph mutations preserving unaffected nodes/edges/configs, backed by SQLite revision history with diff, undo, redo, and rollback endpoints.
3. **n8n-style modular workflow engine** (`core/pipeline_engine.py`, `core/workflow_model.py`, `core/automation_daemon.py`): parallel DAG wave-front execution, `condition_if`, `switch_router`, `merge`, `loop`, retries with `waitBetweenTries`, `continueOnFail`, 5-field cron triggers, and strict input/output port contracts.
4. **VeriGeo 2.0 runtime scientific verification** (`core/verigeo/`): integrated runtime middleware across vector, raster, DEM, spatial statistics (Moran's I, FDR LISA, Getis-Ord Gi*, GWR), and spatial ML with Tier-1 safe auto-repair and ground-truth benchmarking.
5. **Dynamic zero-fabrication dashboards** (`core/visualization_registry.py`, `core/dashboard_synthesizer.py`, `core/browser_verifier.py`): 12 composable primitives bound strictly to live execution outputs, verified in headless Chromium via Playwright.
6. **COG windowed streaming & performance** (`core/geoai/stac_catalog.py`, `core/geoai/cog_io.py`, `core/data_lake.py`): AOI-first streaming and caching avoiding full-scene GB downloads.
7. **Hardened security & copyright compliance** (`core/code_sandbox.py`, `core/api_client.py`, `scripts/check_copyright.py`): subprocess sandbox blocking reflection/dunder escapes and unsafe imports, SSRF validation on outbound downloads/webhooks, sanitized subprocess environments, and verified proprietary copyright headers.

---

## 2. Removed Hardcoded Logic, Templates, Mocks & Dead Code

| File / Path | Removed Logic | Replacement / Outcome |
|---|---|---|
| `core/agents/prompt_to_flow.py` | Deleted legacy prompt-to-flow shim | Replaced by `AutonomousWorkflowAgent` & `AutonomousAgentEngine` |
| `core/scientific_burn_severity.py` | Deleted hardcoded dNBR burn-severity pipeline | General dynamic scientific workflows + VeriGeo 2.0 runtime validation |
| `core/nodes/pipeline_nodes.py` | Removed duplicate `nasa_eonet` branches, 370-line `DEFAULT_PYTHON_CODE` template, hardcoded `ndvi`/`multi_source`/`open_meteo`/`open_meteo_aqi` branches, `isAirportDash` 6 km hack, OpenSky/EONET hardcoding in `_extract_generic_geojson`, hardcoded `ReplicateSam3Node` defaults, and `ast.Pow` expression loophole | Minimal contract-preserving GeoJSON/fan-in pass-through; dynamic labels & tiled mask rasterization; `validate_url` SSRF checks in `_http_json`, `_send_webhook`, `_download_artifact`; added `SwitchRouterNode` & `MergeNode` |
| `core/memory_store.py` | Removed hardcoded Indian city list and keyword triggers | SQLite FTS5 semantic search (`memories_fts`), `episodic_lessons` table, and `rev_id` chat history migration |
| `core/web_search.py` | Removed `_GREETINGS` and `_SEARCH_TRIGGERS` keyword gate | `should_search_web` deprecated returning `False`; search is opt-in or tool-driven |
| `core/api_registry.py` | Removed static `DEFAULT_SEED_APIS` | Pure dynamic registration & probing (256 KB cap) |
| `core/automation_daemon.py` | Removed synthetic `PASS-0001` satellite telemetry | Atomic locked persistence, 5-field `cron_matches`, and `check_project_schedules` |
| `core/agents/multi_agent_swarm.py` | Removed keyword specialist router, fake `time.sleep(0.1)` specialist, and `core_swam_scout` typo | Clean registry-driven delegation |
| `core/agent_orchestrator.py` | Removed unreachable LST/GLOF/spectral templates and fake Open-Meteo/USGS trace strings | Real runtime traces only |
| `core/dynamic_compiler.py` | Removed `_legacy_deterministic_modify_flow`, `_decompose_intent_into_stages`, `_heuristic_decompose`, `_generate_title`, and synthetic GeoJSON prompt encouragement | Native autonomous planning + conservative schema-only fallback; restored hardened `execute_custom_code` delegating to `code_sandbox` |
| `core/scientific_literature.py` | Replaced static/canned literature output | Live OpenAlex + Crossref retrieval |
| `core/report_generator.py` | Replaced hardcoded report template | `DynamicReportGenerator` (`ScientificReportGenerator` alias) |
| `backend/server.py` | Removed fake `train_custom_model` (`mAP_50`/`.pt` -> HTTP 501), hardcoded burn-severity/dNBR routes, static `GAS_AGENTS`, Delhi `[28.6139, 77.2090]` fallback, `casual_fallbacks` dict, undefined `_load_desktop_session()` call, and dead handler block | Dynamic `_discover_gas_agents()`, `/api/projects/{pid}/{verification,report,revisions,undo,redo,rollback,dashboard/verify}`, `/api/agent/run{,/stream}` |
| `ui/index.html` & `ui/designer.html` | Removed fabricated `PYTHON_STARTERS` values, `DASHBOARD_TEMPLATES`, and Delhi/Valencia/Himachal/Pune fallback markers | Undo/Redo menu + `Ctrl+Z`/`Ctrl+Shift+Z`, persistent `deleteNode`/`clearCanvas`, fixed `card_` DOM ID mismatch and duplicate chat execution |
| `core/autonomous_agent.py` | Removed `human_approval`/`wait` synthesis instruction from planner prompt; fixed `_resolve_edge_ports` silently rewriting invalid named handles; excluded workflow-node edits from `dashboard_edit` | Automated graphs only; strict named-port validation |

---

## 3. Architectural Upgrades Across Core Pillars

- **Autonomous Agent Engine** (`core/autonomous_engine.py`, `core/agent_tools.py`): Multi-step tool-calling loop with reasoning, dynamic task planning, STAC/API/workspace discovery, isolated Python execution, VeriGeo verification, autonomous self-repair, and Playwright verification.
- **Surgical Editing & Version History** (`core/surgical_editor.py`, `core/version_store.py`): SQLite-backed project revisions supporting full diff, undo, redo, and rollback while preserving unaffected nodes, edges, and configurations.
- **n8n-Style Execution Engine** (`core/pipeline_engine.py`, `core/queue/job_store.py`, `core/queue/worker.py`, `core/workflow_model.py`): Parallel topological wave-front execution (`ThreadPoolExecutor`), expression resolution (`$json`, `$node["Title"].json`, safe `CALDREXA_PUBLIC_*` `$env`), branch skipping (`true_out`, `false_out`, `case_0..3`, `default_out`), `disabled`, `continueOnFail`, `waitBetweenTries`, and strict `NodeRegistry.register(..., override=False)`.
- **VeriGeo 2.0 Runtime Verification** (`core/verigeo/`): New modules `vector_ext.py`, `dem_ext.py`, `spatial_stats.py` (Global Moran's I, Benjamini-Hochberg FDR LISA, Getis-Ord Gi*, GWR), `ml.py`, `ground_truth.py`, and `runtime.py` (`VeriGeoRuntimeMiddleware` with Tier-1 auto-repair and SVR persistence).
- **Dynamic Dashboards & Browser Verification** (`core/visualization_registry.py`, `core/dashboard_synthesizer.py`, `core/browser_verifier.py`): 12 composable data-driven visualization primitives with zero fabricated fallback metrics, validated with headless Chromium via Playwright.
- **COG Windowed Streaming** (`core/geoai/stac_catalog.py`, `core/geoai/cog_io.py`, `core/data_lake.py`): Planetary Computer STAC search and AOI-windowed GeoTIFF/COG range reads with local caching and SSRF-validated URLs.
- **Hardened Python Sandbox** (`core/code_sandbox.py`): Subprocess isolation (`python -I`), sanitized environment, secret stripping, dunder/reflection blocking, `scientific_mode` profile, stdout/stderr line capture into structured `logs`, `IsolatedExecutionError` preserving `error_type`/`logs`/`remote_traceback`, and sentinel-framed JSON IPC.

---

## 4. Verification & Automated Quality Gates

| Gate | Command | Result |
|---|---|---|
| Bytecode compilation | `python -m compileall -q backend core web_portal scripts tests` | **PASSED** (exit 0) |
| Copyright & license compliance | `python scripts/check_copyright.py` | **PASSED** (exit 0, all first-party staged/tracked files verified; third-party `services/gas/` & `core/verigeo/upstream/` preserved) |
| Security & secret scan | `python scripts/security_audit.py --skip-dependencies` | **PASSED** (exit 0, `Secret scan: passed`) |
| Full `pytest` suite | `python -m pytest -q --tb=short` | **PASSED** (`230 passed, 2 warnings, 17 subtests passed in 392.17s`, 0 failures, exit 0) |

### Key Regressions Fixed During Audit
- Restored missing `def _extract_lat_lon(...)` in `HttpRequestNode._extract_generic_geojson`.
- Restored `DynamicCompilerEngine.execute_custom_code` delegating cleanly to `core.code_sandbox.execute_isolated_python`.
- Avoided double `_raster_layer_from_download` calls during DEM mosaicking and capped default DEM `max_downloads` at `4`.
- Fixed `req.history[-6:]` `TypeError` when `req.history` is `None` in `backend/server.py`.
- Fixed `core/autonomous_agent.py::_resolve_edge_ports` masking invalid named ports (`"does_not_exist"`).
- Fixed `core/dynamic_compiler.py` explicit bbox validation ordering, delete-clause scoping (preventing trailing `reconnect`/`keep` clauses from matching unrelated nodes), and add-after clause stripping + outgoing edge splicing.
- Fixed `OutputDashboardNode` synthesis thread to `daemon=True` so hung upstream LLM calls never block process exit.
- Fixed `core/code_sandbox.py` stdout/stderr capture into structured `logs` without relaxing `sys` import blocking.

---

## 5. Live Production Validation Benchmarks

Source artifact: [`docs/validation_artifacts/production_validation_summary.json`](validation_artifacts/production_validation_summary.json) (captured `2026-12-27T11:57:26Z`).

| # | Benchmark | Status | Key Measured Metrics |
|---|---|---|---|
| 1 | **100 Diverse Unseen Multilingual Prompts (live LLM)** | **PASS** | **97 / 100 (97.0%)** valid structured responses; **8/8** ambiguous prompts clarified; avg latency `8.614s`, p95 `91.878s`, wall `194.53s`. Details: [`100_prompts_results.json`](validation_artifacts/100_prompts_results.json). |
| 2 | **30 Consecutive Surgical Edits + Versioning** | **PASS** | **30** sequential edits applied; **31** revisions persisted; **0** preservation violations; undo `True`, redo `True`, rollback to initial `True`. |
| 3 | **30-Node Complex DAG Execution** | **PASS** | **30** nodes, **37** edges; **26** completed, **4** skipped conditional branches; elapsed `6.328s`; status `success`. |
| 4 | **VeriGeo 2.0 Ground-Truth Scientific Accuracy** | **PASS** | **99.82%** overall — `spectral_index_ndvi`: **100.0%** (R²=1.0, RMSE=0.0); `dem_unit_repair`: **100.0%** (RMSE=0.0); `spatial_stats_gwr`: **99.905%** (Moran's I=`0.900027`, p=`0.005`, 5 FDR hotspots); `vector_defect_detection`: **100.0%**; `spatial_ml_verification`: **99.0%** (macro-F1=`0.98`, mIoU=`0.960784`); `verigeo_runtime_repair`: **100.0%**. |
| 5 | **Live Planetary Computer COG Windowed Streaming** | **PASS** | Collection `cop-dem-glo-30` (`Copernicus_DSM_COG_10_N28_00_E077_00_DEM`); window `180×180`; **`129,600 B`** transferred vs `41,679,883 B` full scene (**99.69% bytes avoided**); first read `7.558s`, cached repeat **`0.064s`** (`cache_hit_on_repeat: true`); peak RSS `107.29 MB`. |
| 6 | **Playwright Headless Chromium Dashboard E2E** | **PASS** | HTTP `200`; **0** console errors, **0** page errors, **0** failed requests; **2/2** KPI data fidelity matched; **1** visible canvas; elapsed `3.485s`. Screenshot: [`browser_e2e_screenshot.png`](validation_artifacts/browser_e2e_screenshot.png). |
| 7 | **Security, Stress & Accelerated 50-Cycle Soak** | **PASS** | SSRF metadata (`169.254.169.254`) blocked; sandbox escape blocked; **50/50** soak cycles ok, **0** failures, wall `15.33s`; RSS `196.82 MB` → `196.85 MB` (**`+0.04 MB`** drift). |

---

## 6. Unresolved Items & Operational Prerequisites

These items are reported honestly and are not claimed as complete:

1. **Full 24–72 Hour Continuous Wall-Clock Soak Test**: A continuous 24–72h run cannot finish within an interactive session. The unattended production harness is delivered at [`scripts/soak_test_24_72h.py`](../scripts/soak_test_24_72h.py) (`python scripts/soak_test_24_72h.py --hours 24` or `--hours 72`) and must be executed on the target deployment host before SLA sign-off.
2. **GitHub Actions Billing Lock**: Remote GitHub Actions CI jobs (`push` and `pull_request` workflows) are currently blocked before starting with `The job was not started because your account is locked due to a billing issue.` This is an account-level GitHub billing issue, not a code failure.
3. **Free-Tier Live LLM Latency & Format Variance**: During the 100-prompt live evaluation against the free-tier endpoint, 3/100 prompts experienced timeouts or malformed JSON (`p95 = 91.878s`). For production SLAs, configure a dedicated/paid provider (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `GEMINI_API_KEY`) via the Secrets Vault / `.env`.
4. **Container-Level Multi-Tenant Isolation**: Static AST policy and `python -I` subprocess isolation provide defense in depth; untrusted multi-tenant custom Python execution still requires OS/container sandboxing and egress firewalling in deployment.

---

## 7. Production Readiness Verdict

**Status: Engineering-Ready for Staging & Unattended Soak Gate (Conditional Go).**

All architectural refactors, hardcoded-template removals, VeriGeo 2.0 integrations, surgical editing/versioning APIs, n8n workflow extensions, COG streaming, security checks, copyright gates, and automated tests pass locally. Final production GA sign-off requires resolving the GitHub Actions billing lock, running `scripts/soak_test_24_72h.py --hours 24` (or `72`) on the target host, running `pip-audit`/container scanning in CI, and configuring a dedicated LLM provider with guaranteed latency SLAs.
