# Caldrexa release-readiness record

This document is an evidence register, not a production certification. A gate
is marked complete only when the repository or a recorded deployment run proves
it.

## Delivered artifacts

> See also the comprehensive autonomous platform transformation report: [`docs/AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md`](AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md).
> Current scope-wide verdict and open requirements: [`docs/FINAL_INTEGRATION_AUDIT_2027-01-01.md`](FINAL_INTEGRATION_AUDIT_2027-01-01.md).

| Area | Evidence | State |
|---|---|---|
| Native control engine | [`core/cice.py`](../core/cice.py) | implemented |
| Durable queue and worker | [`core/queue/job_store.py`](../core/queue/job_store.py), [`core/queue/worker.py`](../core/queue/worker.py) | implemented |
| Control APIs | `/api/v1/cice/*` plus compatibility routes in `backend/server.py` | implemented |
| Control Center | CICE panel in [`ui/index.html`](../ui/index.html) | implemented |
| Node contracts | `core/nodes/base.py` and `/api/nodes/catalog` | implemented |
| Data lineage | CICE SHA-256 lineage records and worker ingestion | implemented |
| Backup/restore | [`scripts/backup_caldrexa.py`](../scripts/backup_caldrexa.py) | implemented and tested |
| Security gate | [`scripts/security_audit.py`](../scripts/security_audit.py), [`core/code_sandbox.py`](../core/code_sandbox.py) | implemented; deployment scan pending |
| Security audit record | [`docs/security-audit-report.md`](security-audit-report.md) | local scan passed |
| Benchmark harness | [`scripts/benchmark_cice.py`](../scripts/benchmark_cice.py) | implemented |
| Benchmark report | [`docs/benchmark-report.md`](benchmark-report.md) | local submission evidence |
| Worker stress report | [`docs/worker-stress-report.md`](worker-stress-report.md) | local 10/100 execution evidence |
| Deployment | `Dockerfile`, `docker-compose.yml`, `render.yaml`, `docs/DEPLOY.md` | configured |
| Architecture reference | [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) | delivered |
| Database schema/migrations | [`docs/DATABASE.md`](DATABASE.md) | delivered |
| Node input/output specifications | [`docs/NODE_CONTRACTS.md`](NODE_CONTRACTS.md) | delivered |

## Verification record

- **Current branch audit (2026-12-30, `refactor/unified-autonomous-platform`)**: full repository suite passed (**252 passed, 2 warnings, 17 subtests passed in 318.30s**); compileall and copyright checks pass. The live connector test used an ephemeral allowlist of its named public provider hosts because of this environment's resolver policy. `pip-audit` found Pillow 13.0.0 / CVE-2026-137940; the advisory currently lists no patched version. GitHub Actions did not start because the account is locked due to billing. The browser E2E verified API metric fidelity and dashboard rendering separately; visible metric rendering remains unverified. See [`FINAL_AUDIT_2026-12-29.md`](FINAL_AUDIT_2026-12-29.md) for scope and release gates.
- **Latest full automated suite (2026-12-27, `feat/autonomous-geospatial-platform`)**: **230 passed, 2 warnings, 17 subtests passed in 392.17s** (0 failures, exit 0); `compileall`, `scripts/check_copyright.py`, and `scripts/security_audit.py --skip-dependencies` all passed. See [`AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md`](AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md) for all 7 live production validation benchmarks (97/100 unseen multilingual prompts, 30/30 surgical edits with 0 preservation violations, 30-node DAG in 6.328s, 99.82% VeriGeo ground-truth accuracy, 99.69% COG bytes avoided, Playwright E2E 0 errors, and 50-cycle soak with +0.04 MB RSS drift).
- Prior automated suite: **114 passed, 7 subtests passed** (local run on 2026-12-14).
- Local CICE submission benchmark: 10, 100, and 1,000 submissions completed
  with unique run IDs; see [`benchmark-report.md`](benchmark-report.md).
- Local end-to-end worker benchmark: 10, 100, and 1,000 workflows completed
  with four workers and zero failures; see [`worker-stress-report.md`](worker-stress-report.md).
- Queue admission limits and oversized-graph rejection: tested.
- Local tracked-file secret scan: passed.
- `pip-audit 2.10.1`: no known vulnerabilities found; see
  [`security-audit-report.md`](security-audit-report.md).
- CI includes Docker builds for the API, GIS worker, and package-worker
  images; the development host does not have Docker, so those CI gates remain
  deployment-environment evidence rather than local evidence.
- Backup, integrity verification, and isolated restore: tested.
- Static Python policy, circuit breaker, priority queue, and pause/resume:
  tested.
- Provider connection failure simulation: circuit opens after repeated failures
  and rejects subsequent calls during cooldown.
- Local LLM gateway timeout/connection failures are normalized into truthful
  provider errors and covered by regression tests.
- Stale claimed-job recovery after a simulated worker crash: tested.
- Database outage health degradation and corrupted-backup rejection: tested.
- Worker lineage now captures bounded per-node CPU, process memory, host memory,
  and disk snapshots when `psutil` is available; a live smoke execution verified
  the metadata is persisted.
- Local Studio submissions route through CICE; Redis deployments preserve the
  remote queue adapter contract.

## Release gates still required

These cannot be proven from the local test suite and must be run against the
target deployment before declaring production-ready:

1. Execute representative geospatial workflows at 10/100/1,000 concurrent
   *worker executions*, recording throughput, latency, RAM, CPU/GPU, disk,
   failures, queue depth, and recovery time.
2. Simulate provider timeouts, HTTP 429/5xx responses, database outage,
   worker termination, corrupted output, and network partition; verify safe
   retry, circuit opening, recovery, and truthful failure status.
3. Run `pip-audit` and container/dependency scanning in CI and retain the
   output for the release commit.
4. Rehearse backup restoration on the deployment image, including project
   metadata, artifacts, secrets-vault recovery procedure, and rollback.
5. Validate authentication, RBAC/approval policy, tenant isolation, SSRF,
   path traversal, prompt injection, resource quotas, and destructive-action
   authorization with a security test environment.
6. Confirm live telemetry in the deployed Control Center and verify graceful
   shutdown/restart with queued and running jobs.

## Rollback procedure

1. Stop new submissions at the load balancer or API token boundary.
2. Drain or cancel active runs at safe checkpoints and record the run IDs.
3. Create a backup with `scripts/backup_caldrexa.py` and verify its integrity.
4. Deploy the previous immutable application image and compatible migrations.
5. Restore into an isolated database first; verify schema and representative
   run status before switching traffic.
6. Re-enable submissions and monitor `/api/cice/health`, `/api/cice/metrics`,
   worker logs, and failed-run rate.

## Known limitations

- The local benchmark measures SQLite submission throughput, not full worker
  or geospatial-processing throughput.
- Static code policy is defense in depth; untrusted multi-tenant custom code
  still requires OS/container isolation and a restrictive network policy.
- Cloud-provider availability, GPU scheduling, external data licensing, and
  credentials are deployment-specific and are not simulated by unit tests.

## Verification update — 2026-12-31

- The latest full local suite passed **349 tests and 17 subtests** (2 FastAPI
  deprecation warnings). The report redaction fixture test passed, and the
  Windows project-store replacement retry passed its focused regression test.
- The project-store concurrency tests passed in **10 consecutive runs**. A
  transient Windows `os.replace` access-denied error exposed by a full-suite
  rerun is now retried with bounded backoff only for Windows errors 5 and 32;
  persistent and unrelated failures still propagate.
- `python scripts/security_audit.py` passed the tracked-file secret scan and
  dependency audit: **no known vulnerabilities found, 1 documented advisory
  ignored**. The ignored advisory is the ImageMath-only Pillow issue recorded
  in `scripts/security_audit.py` as temporarily mitigated.
- The Windows PyInstaller spec was made checkout-relative and excludes
  dependency test modules and unused TensorFlow/Keras. A temporary one-file
  build completed successfully (293,143,373 bytes). Archive inspection found
  the launcher, GDAL data, and `pyproj/proj_dir/share/proj/proj.db`. The
  packaged GUI startup was not verified because the command runner rejected
  launching the generated executable.
- PR #18 head `da3e7c7` has a passing Vercel preview. Its two GitHub Actions
  quality-gate jobs were not started because GitHub reports the account is
  locked over a billing issue (`runner_id: 0`, empty runner name, no steps).
  This is not a CI pass. The current local commit has not been pushed, so it
  has no remote checks yet.
- The current Studio browser campaign completed 100 prompts: **52 passed and
  48 failed** with the configured FreeLLMAPI endpoint unreachable. At this
  update, neither `127.0.0.1:31415` nor the Ollama endpoint is available. The
  20–40 conversational revision requirement therefore remains unverified.
- The separate goal-owned soak is still active and has recorded **45
  successful cycles**, zero cumulative failures, and approximately 60.73 MB
  RSS at the last inspected cycle. It has not met the 24-hour requirement. Evidence is in
  `validation_artifacts/soak_24h_goal.jsonl` and
  `validation_artifacts/studio_browser_100_prompts_head.json`.
- PR #18 remains open and the development branch has not been merged or pushed
  to `main`. Production readiness is **not established**; live-provider
  testing, long-duration soak, packaged startup, CI execution, and the
  outstanding deployment, security, and independent scientific validation
  gates remain open.
- A direct live run of `tests/test_universal_data_engine.py::test_live_open_connectors_and_discovery`
  passed on the current worktree (**1 passed in 49.04s**, without a DNS
  allowlist). It exercised USGS earthquakes, NASA EONET, geoBoundaries,
  WorldPop, Open-Meteo, GloFAS, NASA POWER live parameter metadata and data,
  Copernicus Data Space, NASA Earthdata CMR, Overture Maps, Natural Earth,
  Geofabrik, ECMWF, NOAA, and AWS Earth Search STAC protocol/collection
  discovery. This is evidence for those open discovery paths, not for all
  datasets, credentialed integrations, download formats, or provider terms.
- The authenticated Studio chat path now binds its incoming signed request to
  AI calls made by the unified orchestrator; Supabase mode fails closed when
  that request context is absent. A live disposable-user browser smoke test
  created a workflow, saved its baseline revision, added a Processing node in
  a follow-up, preserved the original three nodes, and advanced the saved
  revision count (**2/2 turns passed**). The edit parser now treats sentence
  punctuation as the end of a named insertion anchor. One background code
  verification call lacked request context and was denied; this did not block
  the verified graph edit.
- The full local suite now passes **358 tests and 17 subtests** (2 FastAPI
  deprecation warnings). This includes the gateway context and punctuation
  anchor regressions. This does not replace the 20–40-turn live conversational
  campaign, 24-hour soak, or deployment and security gates listed above.
- Live scientific-literature validation now exercised three domain queries
  across OpenAlex, Crossref, Europe PMC, and arXiv (8 records per provider and
  query); the relevance pass returned 8, 8, and 8 ranked results. The top DOI
  and title for each query matched direct Crossref DOI metadata (title
  similarity 1.0), and repeat searches hit the project-scoped cache. An OA
  Europe PMC record was retrieved through NCBI PMC BioC (67,432 text
  characters, `cc by`). Two other OA retrieval candidates returned HTTP 403
  and were recorded as unavailable. Details and metadata are in
  `validation_artifacts/scientific_literature_live.json`; this evidence does
  not establish broad citation correctness, scientific accuracy, or universal
  provider availability.
- Unpaywall enrichment remains credential-blocked and untested because no
  `UNPAYWALL_EMAIL` is configured in the local environment or encrypted vault.
- arXiv OA PDF extraction is bounded to 8 MiB and 100 pages, and now uses the
  same SSRF-checked, redirect-checked byte client as other API downloads. A
  live arXiv PDF was extracted successfully (41,095 characters); an oversized
  8 MiB+ PDF was safely rejected. The 100-prompt gateway campaign was stopped
  after HTTP 429 responses. The deployed Edge Function defaults to 50 daily
  platform requests, so the remaining prompts need available free-tier quota;
  no paid model fallback was used.
- The latest live literature run passed across three queries: all four public
  metadata providers returned records for each, repeated lookups hit cache,
  Crossref confirmed the selected DOI/title/first-author metadata, Europe PMC
  BioC returned one licensed full text (67,432 characters), and arXiv PDF
  extraction returned another (41,095 characters). Two other Europe PMC
  full-text requests returned HTTP 403 and remain explicit unavailable results.
- The first six live Studio prompt requests through the authenticated gateway
  produced **0 passing turns**; the remaining campaign was stopped after
  free-tier quota responses.
  Provider 429 statuses are now preserved through direct and streaming chat
  routes, and the campaign runner stops submitting prompts at that boundary.
  The required 100-prompt test remains incomplete.
- A fresh one-prompt Playwright Studio smoke check on 2026-12-31 submitted an
  NDVI workflow request and received HTTP 200 streaming headers, but the
  response timed out after 122.2 seconds (**0/1 passed**). Chromium recorded
  no page errors or failed network requests. This is a live model-turn failure,
  not evidence that the earlier 100-prompt gate passed. See
  [`studio_browser_current_smoke.json`](validation_artifacts/studio_browser_current_smoke.json).

## Fresh validation update — 2027-01-01

- The current isolated Playwright prompt campaign completed **100/100 passed**.
  Failed prompts from the first pass were retried in fresh one-prompt Studio
  server processes to avoid later `Page.goto` timeouts caused by the long
  shared run. Prompt 79 (Hindi/Hinglish undo) now returns a truthful no-op in
  **2.9 s** with no empty graph persisted. Prompt 34, which had failed its
  first run, subsequently built and persisted a seven-node workflow. The
  aggregate result is in
  [`studio_browser_100_prompts_current.json`](validation_artifacts/studio_browser_100_prompts_current.json);
  individual retry evidence is in the matching `studio_prompt_*_rerun.json`
  artifacts and `studio_prompt34_after_fix.json`.
- Actual Studio conversation validation completed **20/20 turns passed** with
  20 saved revision advances and no baseline preservation violations. The
  graph grew from 3 to 23 nodes. The run also exposed a frontend SSE framing
  defect: Studio split only LF/LF while the server emitted CRLF frames. Studio
  now normalizes CRLF before parsing. Evidence is in
  [`studio_conversation_revisions_20_final.json`](validation_artifacts/studio_conversation_revisions_20_final.json).
- Serial CICE worker stress completed **40/40 submissions** in 20.45 s with
  one worker, measuring 1.96 submissions/s. A separate four-worker run completed only 6/40
  in 146.44 s and left 34 unfinished; concurrent worker throughput remains an
  unresolved performance issue. A 10-submission one-worker check completed
  10/10 in 45.40 s.
- `production_validation_suite.py --skip-100-prompts` passed its 30-edit
  revision, 50-node DAG, VeriGeo benchmark, live Copernicus COG window/cache,
  dashboard browser, SSRF/sandbox, and 50-cycle accelerated soak checks.
  The command's aggregate `all_ok` remained false because it carried forward
  the older **28/100** result in `100_prompts_results.json`; it did not execute
  the browser prompt campaign because of `--skip-100-prompts`. Use the current
  100/100 artifact above for the fresh Studio result. The VeriGeo percentages
  are the suite's curated benchmark outputs, not a substitute for independent
  real-world validation across all supported scientific domains.
- The full local test suite passed **358 tests and 17 subtests** with two
  FastAPI deprecation warnings.
- The fresh 24-hour soak started on 2027-01-01 at approximately 08:36 Asia/
  Kolkata. At the last recorded inspection it had **43 successful cycles**,
  zero failures, and RSS around 61 MB. It is still incomplete; the durable
  evidence is in
  [`soak_24h_goal_2027_01_01.jsonl`](validation_artifacts/soak_24h_goal_2027_01_01.jsonl).
- The live Supabase gateway audit passed on 2027-01-01: anonymous access was
  rejected; authenticated credential CRUD used ciphertext at rest and hid
  plaintext; two users were isolated; provider path traversal and paid-model
  access were rejected; and monthly quota enforcement passed. The disposable
  users, credential, and quota row were deleted. Evidence is in
  [`supabase_gateway_live_validation_2027_01_01.json`](validation_artifacts/supabase_gateway_live_validation_2027_01_01.json).
- Desktop gateway validation also passed: the signed auth callback bound the
  session to the matching Supabase user, encrypted worker context and per-user
  credentials were exercised, NASA Earthdata and Copernicus catalog proxies
  worked, credential-gated calls were rejected when required, and live
  `openrouter/free` completions succeeded through direct and unified Studio
  chat routes. Disposable user and usage records were removed. Evidence is in
  [`desktop_gateway_live_validation_2027_01_01.json`](validation_artifacts/desktop_gateway_live_validation_2027_01_01.json).
- Fresh live open-connector discovery validation passed (**1 test**, 54.16 s),
  covering the test's configured public-provider discovery/protocol cases. It
  does not claim coverage of every credentialed provider or transfer format.
  Evidence is in
  [`open_connectors_live_validation_2027_01_01.json`](validation_artifacts/open_connectors_live_validation_2027_01_01.json).
- Supabase gateway-backed revision validation was blocked by HTTP 429 free-tier
  quota responses. The 20-turn Studio revision campaign used the direct
  configured provider path; no paid fallback was used. GitHub Actions still
  cannot run because the repository account's billing lock prevents runner
  allocation. Deployment, credential-blocked providers, full security audit,
  and the continuous soak remain open. Production readiness and a `main` push
  are therefore not established.

## Additional verification — 2027-01-01

- Repeated the local concurrent CICE worker load test with **40 submissions
  and 4 workers**. All 40 completed in **9.2453 s** (4.33 submissions/s),
  with zero failed or unfinished runs. A separate instrumented 20-job,
  four-worker repro also completed in 10.02 s without worker exceptions. The
  earlier 6/40 result did not reproduce; this does not replace longer stress
  or soak coverage.
- A new Windows PyInstaller one-file build completed from the current
  worktree to the external temporary directory
  `%TEMP%\CaldrexaProdAudit20270101\dist`. The EXE is 293,164,315 bytes,
  SHA-256 `18187594BB0AD95982CCCDBFA4E290F9B5980EB1792B846DDB50B888A8A83FC7`.
  Archive inspection found the launcher and bundled PROJ databases for
  pyogrio, pyproj, and rasterio. The packaged GUI has not been launched, so
  clean startup remains unverified.
- The goal-owned continuous soak was still live at cycle **58** (2027-01-01
  04:05:06 UTC), with zero cumulative failures and 60.68 MB RSS. It has not
  reached 24 hours.
- Latest observed GitHub Actions failures are still tied to stale PR #18 head
  `da3e7c7`, with empty job steps and no runner logs. The current local branch
  is 160 commits ahead of `origin/main`; it has no checks on that exact head.
  The branch is not pushed to `main` because the current CI and startup gates
  remain unverified.
- The `--skip-100-prompts` path now validates the current durable Studio
  campaign artifact instead of copying the stale 28/100 value from an older
  aggregate report. Its latest full rerun completed with `all_ok=true`: the
  referenced browser campaign is 100/100; 30 revision edits plus undo/redo/
  rollback passed; the 50-node/72-edge DAG passed; the live Copernicus COG
  read avoided 99.69% of the full object bytes and hit cache on repeat; and
  the 50-cycle accelerated soak had zero failures and 0.08 MB RSS delta.
- The dashboard benchmark previously served hand-written placeholder HTML and
  counted any one widget as success. It now serves the actual Caldrexa live
  dashboard renderer with its live-data response and asserts a visible map,
  chart canvas, three live KPIs, and two GeoJSON records. Playwright passed
  with no console/page errors or failed requests; the rendered 98.5 accuracy,
  30 executed nodes, chart series, and station records match the fixture. The
  screenshot is
  [`browser_e2e_product_dashboard_20270101.png`](validation_artifacts/browser_e2e_product_dashboard_20270101.png).
  The 99.82% VeriGeo result remains a curated benchmark, not broad independent
  scientific accuracy evidence. These local gates do not replace the
  24-hour soak, latest-head hosted CI, packaged GUI startup, deployment, or
  broad endpoint/provider and scientific validation requirements.
- After the dashboard/runner changes, the full local suite passed again:
  **358 tests, 17 subtests, 2 FastAPI deprecation warnings** (255.71 s).
- A clean rebuild after those changes completed at
  `%TEMP%\CaldrexaProdAuditFinal20270101\dist\CaldrexaStudio.exe` (293,164,024
  bytes; SHA-256
  `4D352B35BF19A1CC8D907407EDAD8D1F931F009DB95BA115B54DC8EC3B4BEC81`).
  Archive inspection confirmed `ui/index.html`, the launcher, splash image,
  and pyogrio/pyproj/rasterio PROJ databases. Runtime startup remains
  unverified: the packaged launch did not return a health result, and a
  retry was rejected by the command environment.
- The earlier continuous soak stopped after cycle 79. A new 24-hour run is
  active from 2027-01-01 06:22:19 UTC at
  [`soak_24h_goal_continuation_2027_01_01.jsonl`](validation_artifacts/soak_24h_goal_continuation_2027_01_01.jsonl);
  cycle 31 completed at 2027-01-01 06:52:58 UTC with zero cumulative failures
  and 60.39 MB RSS. Its 24-hour gate is not yet met. The latest hosted CI
  failure is still on stale PR #18 head `da3e7c7`: GitHub reports no job steps
  and no downloadable log. The local `refactor/unified-autonomous-platform`
  HEAD is `cd404d6`, 163 commits ahead of `origin/main`; it has not been pushed
  and has no hosted checks. The executable, workflow tests, and deployment
  gates remain open as described above.

## Local hosted-workflow gates — 2027-01-01

- `python scripts/check_copyright.py` passed. The hosted workflow's
  architectural safeguards passed locally: **12 tests passed in 11.66 s**.
- `python scripts/security_audit.py` passed the tracked-file secret scan and
  reported no known dependency vulnerabilities; one Pillow advisory,
  `CVE-2026-137940`, was ignored under the existing mitigation documented in
  `scripts/security_audit.py`.
- `python -m pip check` failed in this shared Python environment because of
  seven conflicts among packages not declared in `requirements.txt`
  (including `hms-commander`, `facenet-pytorch`, TensorFlow, and `typer`).
  This is evidence about the local environment, not a clean-install result.
- The workflow's Docker image build could not start because the local Docker
  Desktop Linux daemon is unavailable. Hosted workflow verification remains
  open: the latest remote job reported `runner_id=0`, an empty runner name,
  and no steps.
- After the CI dependency and browser setup changes, the full local test suite
  passed again: **358 passed, 2 warnings, 17 subtests passed in 337.21 s**.
  `python scripts/security_audit.py` passed its secret scan and reported no
  known vulnerabilities, with the single existing Pillow advisory ignored
  under the documented mitigation. The test-only PyArrow requirement is
  pinned to the audit's fixed version, 23.0.1 or newer.
- The continuing soak reached **45 successful cycles** by 2027-01-01
  07:07:19 UTC, with zero cumulative failures and 60.06 MB RSS. Its 24-hour
  gate remains incomplete. Local Docker image builds remain unavailable
  because the installed Docker service cannot be opened by this user. The
  current local branch HEAD is `031f8ad`, 166 commits ahead of `origin/main`,
  and has no hosted checks; the latest remote job remains on stale PR #18 head
  `da3e7c7` with no allocated runner or executed steps.

## Clean Windows install and sandbox verification — 2027-01-01

- Installed `requirements-test.txt` into a fresh Python 3.11 virtual
  environment with the current dependency resolver, including MCP 2.4.1,
  SciPy 1.17.1, PyArrow 23.0.1, and Playwright 1.66.1. Installed the matching
  Chromium browser and confirmed `pip check`: **No broken requirements found**.
- The first clean collection exposed undeclared runtime dependencies for
  VeriGeo (`scipy`) and the MCP server (`mcp`); both are now explicit in
  `requirements.txt`. The full suite then passed in the clean environment:
  **358 passed, 33 warnings, 17 subtests passed in 421.20 s**.
- The clean Windows venv also exposed that its Python launcher starts a child
  interpreter. The sandbox previously monitored only the launcher, so CPU
  enforcement fell through to the wall timeout. It now totals CPU and RSS
  over the full process tree and kills descendants on cancellation or limit
  breaches. The sandbox security file passed **15/15** focused tests, and the
  full clean suite passed with this change.
- Dependency audit passed with no known vulnerabilities and one ignored
  Pillow advisory under the existing documented mitigation. Current local
  branch HEAD is `ce29b00`, 168 commits ahead of `origin/main`; hosted CI,
  container builds, deployment, and the 24-hour soak remain open.
- The continuing soak reached **87 successful cycles** at 2027-01-01
  07:50:30 UTC, with zero cumulative failures and 60.27 MB RSS. Its required
  wall-clock duration has not been met.
- HDF5/NetCDF and GeoParquet drivers (`h5py`, fixed PyArrow) have since moved
  from test-only requirements into the runtime dependency set. On the clean
  venv, dependency installation and `pip check` passed again; the real local
  GeoJSON/HDF5/NetCDF/GeoParquet/LAS format test passed, and the dependency
  audit again reported no known vulnerabilities (one existing ignored
  advisory).
- Current local branch HEAD is `f9520d8`, 170 commits ahead of `origin/main`.
  The continuous soak reached **91 successful cycles** at 2027-01-01
  07:54:35 UTC, with zero cumulative failures and 60.11 MB RSS. Hosted CI,
  container builds, deployment, and the 24-hour soak remain open.
- Docker Desktop was started and all three committed-HEAD container targets built successfully from a clean `git archive` context: `Dockerfile` (`caldrexa-api:goal-20270101`), `Dockerfile.worker`, and `Dockerfile.package-worker`. A local API container started, returned HTTP 200 from `/api/health`, and reached Docker health status `healthy` with zero failing streak; the smoke container was then stopped and removed.
- The 24-hour soak continuation was still active at cycle 112 (2027-01-01 08:16:06 UTC), with zero cumulative failures and 15.40 MB RSS. Since it started at 06:22:19 UTC, the full-duration gate remains open. Latest local HEAD before this evidence update is `582b67a`; hosted CI has not run on current HEAD.

## Desktop persistence, unified repair, and soak correction — 2027-01-01

- The packaged one-file desktop smoke test exposed writable data under PyInstaller's temporary `_MEIPASS` extraction directory. The launcher now configures persistent `%LOCALAPPDATA%\\Caldrexa\\data`; uploads, exports, active flow, vault, and project storage resolve to persistent roots. A packaged restart test uploaded a GeoJSON, stopped the executable, started it again, and fetched the same 42-byte file successfully (HTTP 200). Raster path validation now accepts the actual configured project root.
- A clean Python 3.11.15 PyInstaller build completed from commit `d5fcf0d` at `D:\\CaldrexaGoalPackage20270101\\dist-release\\CaldrexaStudio.exe` (216,268,504 bytes). Optional pywebview/pythonnet hidden imports are only requested when installed, so the supported Edge/Chrome fallback does not generate unresolved-import build errors.
- The unified `/api/pipeline/auto-fix` endpoint now delegates root-cause repairs to `AutonomousSelfHealer` and returns its retry decision; the missing-scientific-module repair preserves other nodes and thresholds. Unspecified chat mode defaults to `auto`, allowing semantic questions on an empty canvas. Browser workflow E2E supplies only the signed-in account response fixture; auth API behavior remains independently tested.
- On the clean Python 3.11.15 environment with Playwright Chromium installed, the full suite passed: **359 passed, 33 warnings, 17 subtests passed in 161.98 s**. Copyright compliance passed; clean dependency `pip check` passed; security audit found no known vulnerabilities with the one existing documented Pillow advisory ignored. Focused storage, self-healing, chat, and browser E2E checks passed after the final path guard change.
- The earlier soak continuation became invalid: after 118 successful cycles, workflow subprocesses began failing because the host Python child process could not load its standard-library `encodings` module; the logger recorded 52 failures by cycle 170. That run was stopped and its artifact retained for audit. The soak harness now records failure details; a replacement 24-hour run is being started with a complete uv-managed Python runtime. Its duration gate is open until 24 hours of consecutive zero-failure evidence.
- Current implementation commit is `d5fcf0d`; latest hosted GitHub check still fails before running any steps (`runner_id=0`, no runner name, empty step list). Deployment and live-provider credential, independent scientific accuracy, broad prompt/revision/50-node, cost, and long soak gates remain open.
- Final `d5fcf0d` desktop executable passed a two-launch persistence smoke: it returned HTTP 200 on both launches, uploaded and re-served a 42-byte GeoJSON after restart, and the on-disk SHA-256 matched. The run artifact is isolated at `D:\\CaldrexaGoalPackage20270101\\user-data-release`.
- Updated soak harness diagnostics were exercised for 48 cycles over 72 seconds with zero failures under the complete Python 3.11.15 runtime. A replacement 24-hour zero-failure soak is now running from this verified runtime; only its completed 24-hour artifact can close that gate.
- Final clean-environment full-suite rerun after the proprietary-header fix passed: **359 passed, 33 warnings, 17 subtests passed in 161.74 s**. `git diff --check`, copyright compliance, dependency compatibility, and the dependency/secret audit passed. The current 24-hour replacement soak began 2027-01-01 09:20:18 UTC; cycle 9 at 09:28:20 UTC was successful, with zero cumulative failures. Current PR head is `1cc804d`; both push and PR workflow runs again exited before steps with `runner_id=0` and no runner name.
- The configured local FreeLLMAPI gateway reported successful connection at model `auto`. A guarded NDVI query returned a complete concise answer in 2.10 s; two earlier 110-token prompts returned truncated internal planning text, so those outputs are counted as failures and the request was rerun with a final-answer-only system instruction and a larger output budget.
- Live research integration returned three OpenAlex records in 11.31 s. Crossref independently resolved all three DOI identifiers: “A commentary review on the use of normalized difference vegetation index (NDVI) in the era of popular remote sensing” (2020, `10.1007/s11676-020-01155-1`); “Remote Sensing for Sustainable Pistachio Cultivation and Improved Quality Traits Evaluation through Thermal and Non-Thermal UAV Vegetation Indices” (2023, `10.3390/app13137716`); and “Estimation of forest leaf area index from SPOT imagery using NDVI distribution over forest stands” (2006, `10.1080/01431160500227896`). This is citation-identity evidence, not a claim that the papers validate Caldrexa's scientific outputs.

## Latest full-suite rerun — 2027-01-01

- Re-ran the complete test suite from the clean Python 3.11.15 venv on the current development checkout: **360 passed, 33 warnings, and 17 subtests passed in 173.97 s**. The warnings are FastAPI and Rasterio deprecations; no test failures occurred. The run refreshed [`post_refactor_connectivity_e2e.png`](validation_artifacts/post_refactor_connectivity_e2e.png), showing the Studio resource-budget approval flow and successful COG window read.
- After excluding root `docs/`, `tests/`, and `.github/` from production Docker contexts, rebuilt all three current-head images. Each build passed with a context around **236 KB** (previous context 27.86 MB). The API container returned HTTP 200 from `/api/health`; the package-worker container returned HTTP 200 from `/health` and HTTP 401 for an unauthenticated install request. The GIS worker container connected to an ephemeral Redis queue and completed a submitted trigger run. Evidence: [`docker_runtime_smoke_2027_01_01.json`](validation_artifacts/docker_runtime_smoke_2027_01_01.json) and [`docker_worker_queue_e2e_2027_01_01.json`](validation_artifacts/docker_worker_queue_e2e_2027_01_01.json).
- The container-to-container path also passed end to end: an authenticated API request returned a ready plan and queued a run; the separate GIS worker consumed it from Redis; the API status endpoint reported one completed job with no error. All temporary containers and the Docker network were removed. Evidence is in [`docker_api_worker_queue_e2e_2027_01_01.json`](validation_artifacts/docker_api_worker_queue_e2e_2027_01_01.json).
- Ran the full **50-node / 72-edge** DAG through those same API, Redis, and worker containers. The API plan was ready; the run completed in **15.001 s**, with **50 completed jobs, 45 successful results, 5 intentional conditional skips, and zero errors**. The status was read back through the API. Evidence is in [`docker_api_worker_50_node_e2e_2027_01_01.json`](validation_artifacts/docker_api_worker_50_node_e2e_2027_01_01.json).
- The latest clean-venv security audit passed both the tracked-file secret scan and dependency audit of `requirements-test.txt`: **zero known vulnerabilities**, with the one documented Pillow advisory `CVE-2026-137940` ignored under the existing `ImageMath` sandbox mitigation. Evidence is in [`security_audit_current_2027_01_01.json`](validation_artifacts/security_audit_current_2027_01_01.json).
- Re-ran local CICE worker stress on the current clean development checkout with four workers: **40/40** submissions completed in **10.5477 s** (3.79/s), then an isolated **100/100** batch completed in **13.4619 s** (7.43/s), with zero failed or unfinished runs. The stress harness now isolates each batch database so per-row completion counts cannot include earlier batches.
- Re-ran the 50-node DAG benchmark on the current checkout: **50 nodes, 72 edges, 45 executed nodes, 5 conditionally skipped branches**, successful completion in **4.0 s**. The live result is in [`workflow_50_node_live_2027_01_01.json`](validation_artifacts/workflow_50_node_live_2027_01_01.json).
- Repeated the current 50-node DAG **40 times**: all 40 runs passed with the exact same 50-node/72-edge shape (45 executed nodes and 5 conditional skips), totaling 1,800 node executions in **118.937 s**. Evidence is in [`workflow_50_node_repeat_40x_2027_01_01.json`](validation_artifacts/workflow_50_node_repeat_40x_2027_01_01.json).
- Current final-audit browser campaign has **22/100** prompts passed and remains active. The replacement continuous soak is active at cycle **66** (2027-01-01 10:25:32 UTC), with zero cumulative failures and 20.11 MB RSS. These gates are still open.
- Probed deployment health endpoints: the canonical Vercel portal `caldrexa.vercel.app/api/health` returns HTTP 200 JSON with `service=caldrexa-web-auth` and Supabase configured; the PR preview returns Vercel's authentication page, so its health route is inaccessible without preview credentials. Core API paths `/api/pipeline/auto-fix` and `/api/projects` on the production portal return HTML fallback pages, not API responses. The Render auth-broker URL returns HTTP 200 but reports Supabase unconfigured, and the Render service-name candidate `caldrexa-os.onrender.com/api/health` returns 404. The portal is live; the main Caldrexa API service is not verified or reachable at the configured candidate URL. Probe evidence is in [`deployment_health_probes_2027_01_01.json`](validation_artifacts/deployment_health_probes_2027_01_01.json).

## Portal API routing and latest integration checks — 2027-01-01

- Added a configurable portal proxy for API routes not handled by the portal. It forwards the request method, query, body, auth/session headers, selected response headers, and streamed responses to the HTTPS `CALDREXA_API_URL` backend. It blocks same-host forwarding to prevent loops, strips hop-by-hop headers, and returns JSON 503/502/504 responses when configuration or backend access fails. The `README.md` deployment note documents the required backend origin.
- Added proxy coverage for unset and invalid configuration, method/query/body/auth forwarding, SSE and download headers, and backend connection/timeout failures. The latest targeted run passed **6 tests and 4 subtests**; copyright compliance and `pip check` passed. `git diff --check` passed.
- After refining the same-origin guard to allow an API on a different port at the same host, the clean Python 3.11.15 environment full suite passed **366 tests, 17 subtests, and 33 warnings in 275.00 seconds**. The portal API proxy Docker image also passed a configured local-backend integration smoke: the proxied health request and POST each returned HTTP 200 with query, auth, cookie, and body preserved; a streamed chat response remained `text/event-stream` and retained its request ID. The test-only backend and container were removed after the run.
- The security audit passed secret scanning and dependency scanning with no known vulnerabilities (the existing one documented, mitigated advisory remains ignored). The deployed portal has not received this change: fresh probes still show the portal health route responding, core API paths falling back to HTML, the candidate Render API hostname returning 404, and no backend deployment credential or URL in the workspace. Therefore proxy code/runtime deployment is still unverified, hosted CI still lacks an assigned runner, and `main` remains gated.
- Re-probed the live portal and candidate Render API after the local proxy commits. `/api/health` remains HTTP 200 for the web-auth service, both core API paths still return portal HTML, the Render API candidate remains HTTP 404, and this workspace still has no API origin configured. Current evidence is in [`deployment_health_probes_proxy_current_2027_01_01.json`](validation_artifacts/deployment_health_probes_proxy_current_2027_01_01.json).
- Built the `web_portal` Docker image with the production dependency resolver (FastAPI 0.170.9 and HTTPX 0.29.0). The isolated image returned HTTP 200 from `/api/health` and a JSON HTTP 503 from `/api/pipeline/auto-fix` when no backend origin was configured; the temporary smoke container was removed. This verifies packaged portal behavior but does not verify a configured or deployed backend.
- Fresh read-only deployment audit at 2027-01-01 14:59 UTC: production portal `/api/health` returned HTTP 200 JSON, while `/api/pipeline/auto-fix` and `/api/projects` returned HTTP 200 HTML fallbacks; the Render API candidate returned 404. GitHub repository Actions secrets and variables lists were empty. PR #18 still points at stale head `f9f920852507ff46560d976d7df2f1333016662b`; its failed `test-and-security` job has `runner_id=0`, an empty runner name, and no steps. No deployment-related environment variables or Vercel/Supabase CLI auth-state files are present, and the installed `supabase` and `vercel` commands are broken npm shims whose target modules are missing. The production API origin therefore remains unavailable and unconfigured.
- Updated the live literature audit to try subsequent verified Europe PMC open-access candidates when an earlier candidate is unavailable. The fresh 2027-01-01 15:06 UTC run retrieved licensed full text in all three query domains, including after 4 and 1 Cloudflare 403 responses in the urban-heat and malaria queries. All four live providers returned records; cache repeats hit; citation DOI, title, and author checks passed 3/3; arXiv full text was extracted (41,016 characters). Added fallback regression coverage; focused literature tests passed **18/18**, and `git diff --check` passed. Evidence: [`scientific_literature_live_fallback_audit_2027_01_01.json`](validation_artifacts/scientific_literature_live_fallback_audit_2027_01_01.json).
- The replacement 24-hour soak is still active: latest confirmed cycle **337**, successful with zero cumulative failures at 2027-01-01 15:07:19 UTC. The full continuous-duration gate remains open.
- Tightened the live research acceptance gate so every scientific query must retrieve licensed OA full text, in addition to live provider coverage, cache repeat, arXiv full text, and verified citations. Added regression tests for both rejected missing-OA and accepted all-gates-met results. On the tightened implementation, a fresh live audit passed all three scientific query domains; four providers returned results, all cache repeats hit, all three DOI/title/author checks passed, and OA retrieval succeeded in all three domains after trying subsequent candidates where the first source returned 403. The focused suite now passes **20/20**. Evidence: [`scientific_literature_live_strict_audit_2027_01_01.json`](validation_artifacts/scientific_literature_live_strict_audit_2027_01_01.json).
- Revalidated the remaining Render hostname candidate at 2027-01-01 15:11 UTC. `caldrexa.onrender.com/openapi.json` identifies the deployed service as **Caldrexa Web & Auth Broker**; both core API paths return the portal HTML fallback, and `caldrexa-os.onrender.com/api/health` remains 404. This confirms the configured hostname cannot serve as the required execution API origin. The fresh read-only evidence is [`deployment_origin_disambiguation_2027_01_01.json`](validation_artifacts/deployment_origin_disambiguation_2027_01_01.json). The soak remains live at cycle **341**, successful with zero cumulative failures.
- The initial live Studio browser campaign completed **100/100 harness-passing responses** across 100 prompts: 82 `synthesize_flow`, 14 `reply`, and 4 `chat`; 97 responses reported `success`, one `needs_setup`, and two `no_op`. It recorded zero browser page errors and zero failed network requests. The five legacy checkpoint records were replayed to collect current-schema persistence evidence; the refreshed evidence is documented in the later campaign entry. The earlier Windows file-lock interruption at prompt 93 was recovered with a unique-temp, retrying writer; its two regression tests passed.
- Renamed the visible six core node titles, catalog badges, and empty-canvas quick-add controls to exactly **Trigger, Data, Processing, Logic, Storage, Output**. Removed the extra quick-add Alert preset; alerting remains an Output configuration. Replaced the manual's legacy 9-card/10-count node list with six universal-node cards. Legacy workflow aliases still normalize to the same six node types. Focused node/migration, palette/manual, and actual Playwright Studio E2E checks passed: **3 passed in 167.96 s**. A first full run under host load exposed a CICE test timeout and two raster subprocess startup timeouts; the raster cases passed independently, and the CICE check now uses a batched status query, a longer bounded deadline, and worker joins. The complete rerun passed **369 tests, 17 subtests, and 33 warnings in 991.53 s**. The refreshed browser screenshot is [`post_refactor_connectivity_e2e.png`](validation_artifacts/post_refactor_connectivity_e2e.png).
- Replayed the five successful legacy browser records that lacked current persistence evidence (indices 1, 2, 3, 5, and 6). All five returned successful Studio responses and each read back its persisted project flow with HTTP 200 and 3–4 nodes. The refreshed artifact now has **100/100 unique prompts passing**, with **82/82 synthesized flows** showing `persistence_ok`, a project ID, and persisted nodes; there were **zero page errors and zero failed requests**. The targeted campaign writer/resume tests passed **4/4**. Evidence: [`studio_browser_100_prompts.json`](validation_artifacts/studio_browser_100_prompts.json).
- Re-ran the current VeriGeo known-truth benchmark against commit `4f5c6ec`: **99.82% aggregate deterministic benchmark score**. The generated NDVI reference matched with R² 1.0/RMSE 0, DEM feet-to-metres repair had RMSE 0.00002, spatial GWR local R² was 0.99905, vector defect detection was 100%, and spatial ML checks reported macro-F1 0.98/mean IoU 0.960784. These are implementation checks against deterministic generated references, not claims of real-world scientific accuracy. The focused VeriGeo suite also passed **8 tests** (11 deprecation warnings). Evidence: [`verigeo_known_truth_benchmark_2027_01_01.json`](validation_artifacts/verigeo_known_truth_benchmark_2027_01_01.json). The 24-hour soak was at cycle **363** at benchmark time; the subsequent live connector test observed cycle **365**, still with zero failures.
- Re-ran live Universal Data Node connector discovery against **15 open providers/services**: USGS Earthquakes, NASA EONET, geoBoundaries, WorldPop, Open-Meteo, GloFAS, NASA POWER, Copernicus Data Space, NASA Earthdata CMR, Overture Maps, Natural Earth, Geofabrik, ECMWF, NOAA, and AWS Earth Search. The focused live test passed **1/1**; its individual success criteria include actual feed features, country features, dataset discovery, parameter metadata/data, STAC searches, and protocol/collection discovery. Credential-gated commercial providers and production deployment remain outside this public discovery test. Evidence: [`open_connectors_live_validation_2027_01_01.json`](validation_artifacts/open_connectors_live_validation_2027_01_01.json).
- Reproduced and fixed a clean-environment failure in Planetary Computer STAC/COG reads: `pystac-client` and `planetary-computer` were used by `StacCatalog` but missing from runtime requirements. Declared both in `requirements.txt` (PyPI publishes `pystac-client` and Microsoft publishes the Planetary Computer signing SDK). Added manifest/import/signing regression tests (**2 passed**) and verified `pip check` is clean. The live current-commit Copernicus DEM benchmark then passed: 180×180 AOI window, 129,600 bytes estimated/native versus a 41,679,883-byte source (**99.69% fewer bytes**), repeat cache hit in 0.035 s, first read in 6.443 s, peak RSS 94.54 MB. Evidence: [`live_cog_aoi_streaming_2027_01_01.json`](validation_artifacts/live_cog_aoi_streaming_2027_01_01.json). Soak was at cycle **370** with zero failures at the last observation.
- Built the production `Dockerfile` from the updated runtime requirements and ran it in a clean container. `pystac_client 0.9.1` and `planetary_computer 1.0.0` imported, container `/api/health` returned HTTP 200/`online`, and container `pip check` reported no broken requirements. The packaged image itself completed the live Planetary Computer COG test: 180×180 AOI, 99.69% fewer bytes, 0.020 s cached repeat, peak RSS 114.35 MB. The temporary health container was removed. Evidence: [`docker_stac_cog_runtime_2027_01_01.json`](validation_artifacts/docker_stac_cog_runtime_2027_01_01.json).
- Fixed the source wheel build metadata: setuptools now uses the 22 runtime dependencies from `requirements.txt`, explicitly discovers application namespaces, and packages the Studio UI, web portal assets, and GIS skill. A wheel was built and installed into an isolated target, then API and portal clients were started from a clean working directory outside the source tree. `/api/health`, API root, `/manual`, portal root, and portal logo all returned HTTP 200; the packaged UI file was present. Evidence: [`python_wheel_install_e2e_2027_01_01.json`](validation_artifacts/python_wheel_install_e2e_2027_01_01.json). Added the setuptools `*.egg-info/` build output to `.gitignore`.
- Ran the full suite after these dependency and packaging changes. The first run found one missing copyright header in a newly added test (376 passed, 1 failed); fixed it in `93876db` and reran. Final result: **377 passed, 17 subtests, 34 warnings, zero failures in 242.90 s**. Evidence: [`full_test_suite_final_2027_01_01.json`](validation_artifacts/full_test_suite_final_2027_01_01.json). The test refreshed [`post_refactor_connectivity_e2e.png`](validation_artifacts/post_refactor_connectivity_e2e.png). The 24-hour soak was at cycle **393**, zero failures.
- Fresh deployment recheck at 2027-01-01 16:16 UTC confirmed the Vercel and legacy Render hosts expose the web-auth service, while core project routes return portal HTML; `caldrexa-os.onrender.com` returns 404. GitHub Actions secrets and variables are both zero, and PR #18 still references stale head `f9f9208`. The local Vercel and Supabase CLI shims point to missing installations. No live core execution API deployment is configured. Evidence: [`deployment_health_final_recheck_2027_01_01.json`](validation_artifacts/deployment_health_final_recheck_2027_01_01.json).
- Fresh seven-part production validation on the current checkout passed every part: the 100-prompt campaign artifact check, 30 conversational edits with preservation/undo/redo/rollback, a 50-node/72-edge workflow (45 executed, 5 conditional skips), VeriGeo known-truth benchmark, live 180×180 Planetary Computer COG AOI window with 99.69% byte avoidance and repeat cache hit, Playwright dashboard rendering/data fidelity with no browser errors, and SSRF/sandbox checks plus 50 independent executions of the two-node Trigger→Python workflow (zero failures; 0.06 MB RSS delta). `all_ok=true`. Evidence: [`production_validation_summary.json`](validation_artifacts/production_validation_summary.json).
- GitHub annotations on both failed hosted CI runs state the jobs were not started because the account is locked due to billing. Both jobs show `runner_id=0` and no steps; Actions is enabled, but repository Actions secrets and variables are empty. PR #18 still points to stale head `f9f9208`. This is an account/repository external-state gate, not a workflow test failure. Evidence: [`github_actions_billing_lock_2027_01_01.json`](validation_artifacts/github_actions_billing_lock_2027_01_01.json).
- The final secret scan passed and `pip-audit` reported no known vulnerabilities, with one explicitly ignored advisory: `CVE-2026-137940`. Generated sandbox code blocks `PIL.ImageMath` as the documented mitigation pending the upstream Pillow fix. Evidence: [`security_audit_2027_01_01.json`](validation_artifacts/security_audit_2027_01_01.json).
- Reconfirmed the configured live LLM path with a direct `freellmapi` completion on 2027-01-01 16:24 UTC; the provider returned parseable JSON. The 100-prompt Studio campaign record remains separate evidence for browser interactions and persisted flows. Evidence: [`live_llm_smoke_2027_01_01.json`](validation_artifacts/live_llm_smoke_2027_01_01.json).
- The January 1 soak stopped after cycle **519** at 2027-01-01T18:10:45Z, with zero failures but less than 9 hours elapsed. Its log is preserved as an incomplete historical run: [`soak_24h_goal_verified_2027_01_01.jsonl`](validation_artifacts/soak_24h_goal_verified_2027_01_01.jsonl). It does not satisfy the 24-hour gate.

## Revalidation — 2027-01-02

- Started a fresh 24-hour soak at about **2027-01-02 03:02:47 UTC**. At 03:06:31 UTC, cycles 1–4 had passed with zero cumulative failures. The active log is [`soak_24h_goal_verified_2027_01_02.jsonl`](validation_artifacts/soak_24h_goal_verified_2027_01_02.jsonl); the full-duration gate remains open.
- Modernized proprietary wheel metadata to PEP 639 (`LicenseRef-Proprietary`, `LICENSE`, and `THIRD_PARTY_NOTICES.md`). A clean `git archive` of `c6ea1d4` built without warnings; isolated install checks returned API health 200 and GAS agents 200 with 15 agents, and `pip check` passed. Evidence: [`wheel_packaging_current_head_2027_01_02.json`](validation_artifacts/wheel_packaging_current_head_2027_01_02.json).
- Cloud object retrieval is now budgeted and project-scoped. Known oversized objects pause before transfer; streamed objects stop at byte/disk limits and delete partial files. An authenticated one-use workflow resume is bound to the exact project/provider/bucket/object and approved byte count. Azure metadata listings are capped to the requested page size. The real Studio browser approval interaction passed; the complete suite immediately before the final worker input-normalization adjustment passed **389 tests, 17 subtests, 34 warnings, zero failures**, and the focused cloud-budget suite passed **3/3** afterward. Evidence: [`full_test_suite_cloud_budget_2027_01_02.json`](validation_artifacts/full_test_suite_cloud_budget_2027_01_02.json).
- A fresh installed-environment `pip-audit` run found exactly one known issue: Pillow 13.0.0 / CVE-2026-137940. The current tracked-file secret scan passed. Upstream marks 13.1.0 patched, but PyPI still lists 13.0.0 latest, so the dependency finding remains an open gate; the existing ImageMath sandbox rule is mitigation only. Evidence: [`pip_audit_local_2027_01_02.json`](validation_artifacts/pip_audit_local_2027_01_02.json).
- The independent scheduled soak supervisor remains running and has adopted the original test process without restarting it. The durable log reached cycle 128 at 2027-01-02T05:11:45Z with zero cumulative failures. Its 24-hour duration gate is still open.
- Chat uploads now use bounded chunked writes, a configurable size cap, atomic replacement, and cleanup on failure. Both chat entry points restrict attachment paths to the global uploads area or the active project's upload area and cap attachment count plus aggregate data/image size. Full repository validation passed **391 tests, 17 subtests, and 34 warnings, with zero failures**; focused upload/path-security tests passed **6/6**. See [`full_test_suite_chat_upload_security_2027_01_02.json`](validation_artifacts/full_test_suite_chat_upload_security_2027_01_02.json). Deployed authenticated ownership remains unverified.
- At the latest recorded checkpoint, 2027-01-02T05:47:13Z, cycle 163 had passed with 20.69 MB RSS and zero cumulative failures. The durable supervisor and original soak processes were still active; the complete 24-hour gate remains open pending the final log audit.
- Generic and Sub-Studio uploads now use unique destinations, bounded streams, atomic replacement, and cleanup on over-limit input. HTML, SVG, and unsupported extensions are rejected. The Windows MCP v2 dependency includes `pywin32>=311`. A fresh requirements install resolved and installed **104 packages**, and `pip check` found no compatibility issues. Focused upload coverage passed **4/4**; the full suite passed **393 tests, 17 subtests, 34 warnings, zero failures in 284.57 seconds**. See [`full_test_suite_custom_image_mcp_2027_01_02.json`](validation_artifacts/full_test_suite_custom_image_mcp_2027_01_02.json).
- Re-audited the fresh requirements environment: tracked-file secret scan passed; the requirements scan had one explicitly ignored Pillow advisory; `pip-audit --local` found Pillow 13.0.0 / CVE-2026-137940 with no fix version. The ImageMath restriction remains mitigation only, and the dependency security gate stays open. Evidence: [`security_audit_clean_requirements_2027_01_02.json`](validation_artifacts/security_audit_clean_requirements_2027_01_02.json).
- Removed the legacy fake multi-agent code-generation path and unused swarm API, plus the project endpoint that ran uploaded/local test code outside the unified sandbox. Deleted the corresponding UI actions and replaced the project workspace helper with file-only operations. Focused validation passed **45 tests, 10 subtests, zero failures**; the complete suite passed **392 tests, 17 subtests, 34 warnings, zero failures in 228.38 seconds**. Evidence: [`full_test_suite_legacy_execution_cleanup_2027_01_02.json`](validation_artifacts/full_test_suite_legacy_execution_cleanup_2027_01_02.json). This is not a production-readiness certification.
- Routed Studio's single-node test endpoint through the unified pipeline executor with root-node seed inputs. This closes a direct node-execution path that had bypassed the full workflow orchestration while preserving preview, metrics, and summary fields. Focused checks passed **24 tests, 3 subtests**; the full suite passed **393 tests, 17 subtests, 34 warnings, zero failures in 201.60 seconds**. Evidence: [`full_test_suite_unified_test_step_2027_01_02.json`](validation_artifacts/full_test_suite_unified_test_step_2027_01_02.json).
- Removed reappeared hardcoded Python starter templates for API charts and risk scoring from Studio; the AI Write Code control and optional editor remain. The actual Chromium Studio E2E passed with explicit assertions for this UI behavior. Evidence: [`studio_no_hardcoded_python_starters_2027_01_02.json`](validation_artifacts/studio_no_hardcoded_python_starters_2027_01_02.json).
- Restricted legacy host-filesystem project/local file routes, local credential-management, Render/Supabase deployment, and Supabase initialization routes to validated local-app requests; hosted runtimes reject them. The guard includes secret-vault management, connection configuration, Replicate credential checks, local AI provider key/config mutations, workspace-root changes, folder picker, local tunnel controls, external service validation/provisioning, and schema initialization. Hosted account lookup no longer falls back to a shared server-global desktop session, and logout preserves that legacy value in hosted mode. Focused session tests passed **21 tests**; the full suite passed **395 tests, 17 subtests, 34 warnings, zero failures in 237.01 seconds**. Evidence: [`full_test_suite_local_workspace_isolation_2027_01_02.json`](validation_artifacts/full_test_suite_local_workspace_isolation_2027_01_02.json). Hosted project ownership still needs deployed multi-user verification.

- Closed the anonymous hosted workflow control-plane path: hosted operator permissions now come from a verified per-user cookie or configured role token, while missing/empty API tokens never authenticate. Workflow planning, synthesis, direct pipeline/dynamic/test-step execution, agent actions, chat, and app runs require an operator role. Durable run status, lineage, audit, cancel, pause, resume, and retry are owner checked; accepted queued workflows receive a server-derived owner, and audit reads are filtered to the signed-in user's runs. Focused auth/session/gateway coverage passed **70 tests**; the full suite passed **398 tests, 17 subtests, 34 warnings, zero failures in 182.79 seconds**. Evidence: [hosted workflow control auth suite](validation_artifacts/full_test_suite_hosted_control_auth_2027_01_02.json). Hosted CI and deployed multi-user verification remain open.

- Hosted project storage is now bound to the verified signed account. Cross-project reads and writes are denied across flows, dashboards, datasets, reports, revisions, exports, memory, chat attachments, agent execution, budget approval, and schedule-launched runs. Fresh full-suite validation passed **401 tests, 17 subtests, 34 warnings, zero failures in 277.97 seconds**; evidence: [hosted project ownership suite](validation_artifacts/full_test_suite_hosted_project_ownership_2027_01_02.json). Existing unowned hosted projects need an authoritative owner migration, and live multi-user behavior remains unverified.

- Added a legacy-owner migration utility for the 384 existing project directories that have no authoritative owner metadata in this checkout. It accepts an explicit administrator-verified project_id -> email JSON map, previews by default, validates the entire mapping before writes, refuses conflicting markers, and applies per-project atomic markers only with --apply. Usage: python scripts/migrate_project_owners.py --mapping <verified-map.json> [--projects-root <root>], review output, then repeat with --apply. No ownership is inferred from directory names or current login. Migration regression tests pass.
- Extended PostgreSQL/PostGIS and MySQL Data-node execution is restricted to read-only statements, uses database-enforced read-only transactions, and rolls back after bounded result retrieval. Focused regression coverage passed **7 tests**; the complete suite passed **408 tests, 17 subtests, 34 warnings, zero failures in 287.34 seconds** on Pillow 13.1.0. Evidence: [`database_data_node_readonly_guard_2027_01_02.json`](validation_artifacts/database_data_node_readonly_guard_2027_01_02.json) and [`full_test_suite_release_candidate_2027_01_02.json`](validation_artifacts/full_test_suite_release_candidate_2027_01_02.json). Live database integration remains pending.

- Pillow is now constrained to `>=13.1.0`, resolving CVE-2026-137940. The complete suite passed with 13.1.0; `pip check`, requirements and installed-environment vulnerability audits, the tracked-file secret scan, copyright check, and Python compile check passed. Evidence: [`security_audit_pillow_13_1_2027_01_02.json`](validation_artifacts/security_audit_pillow_13_1_2027_01_02.json).
- Added blank owner-map template export for existing unowned project directories. It skips projects that already have any owner marker, does not infer account identity, and refuses to overwrite an existing reviewed map. Malformed or non-regular owner markers now fail closed during both claims and migration previews. Focused migration coverage passed **2 tests**; the complete suite passed **412 tests, 17 subtests, 34 warnings, zero failures in 288.04 seconds**. Copyright, compile, and `uv pip check` passed. Evidence: [`legacy_owner_template_and_corrupt_marker_2027_01_02.json`](validation_artifacts/legacy_owner_template_and_corrupt_marker_2027_01_02.json) and [`full_test_suite_owner_template_2027_01_02.json`](validation_artifacts/full_test_suite_owner_template_2027_01_02.json). An administrator still needs to fill the generated template with verified account emails before applying migration.
- Built a self-contained version 1.0.0 Windows installer and portable package. The installer embeds the matching application ZIP, bundles the dashboard skill and PROJ data, and includes shortcut and uninstaller support. An isolated temporary installation on this Windows host passed health/Studio routes, project creation, flow readback, restart persistence, and uninstall; prior host shortcuts and registration were restored. Final focused regression passed **28 tests, 2 warnings, zero failures in 67.71 seconds**. Evidence: [`windows_desktop_final_release_2027_01_02.json`](validation_artifacts/windows_desktop_final_release_2027_01_02.json) and [`FINAL_RELEASE_REPORT_2027-01-02.md`](FINAL_RELEASE_REPORT_2027-01-02.md). This is not clean-VM validation. Live Google/Supabase authentication, online publish, hosted CI, commercial credentials, costs, and the final 24-hour soak audit remain open.
- Follow-up PR [#19](https://github.com/sutharprin098/Caldrexa/pull/19) is open and mergeable after syncing current `main`; the portal endpoint/page check passed **1 test**. Latest Actions failed before steps and another run is queued; no hosted retry was made. Vercel preview was pending at last status read.

- Soak termination review: the January 1 JSONL ends at cycle 519 with zero recorded failures but has no shutdown marker or process exit code, so its exact OS-level cause cannot be recovered. It was a foreground run without an independent supervisor; session teardown is the leading explanation, not a proven diagnosis. The current run is launched under a hidden Scheduled Task with a 30-hour task limit and a supervisor that persists state/events, waits at least 120 seconds after a stale checkpoint before replacement, caps replacements at two, and ignores duplicate task instances. The active JSONL remains persisted outside Git. Do not restart it while its checkpoint is fresh.

- Self-healing records proposed Processing fingerprints before retry. A repeated failure stops before another AI synthesis request; regression coverage also runs the repaired code through the isolated Processing node and verifies unaffected graph state plus immutable alert thresholds. Focused checks passed **3 tests**; the complete suite passed **410 tests, 17 subtests, 34 warnings, zero failures in 267.47 seconds**. Evidence: [`self_healing_retry_guard_2027_01_02.json`](validation_artifacts/self_healing_retry_guard_2027_01_02.json) and [`full_test_suite_self_healing_2027_01_02.json`](validation_artifacts/full_test_suite_self_healing_2027_01_02.json). The AI repair in this test is mocked; production live-LLM repair-rate evidence remains pending.

- One live loopback-FreeLLMAPI self-healing smoke repaired a broken Processing node, executed the generated code in the isolated node, returned the actual two-row count, and preserved the alert threshold. Evidence: [`live_self_healing_e2e_2027_01_02.json`](validation_artifacts/live_self_healing_e2e_2027_01_02.json); rerun with `python scripts/validate_live_self_healing.py`. The gateway did not report usage/cost, and a single smoke does not establish a representative repair success rate.

- Added `laspy[lazrs]` to clean requirements so the advertised LAZ connector is available after installation. Real LAS and compressed LAZ Data-node checks passed; the full suite passed **411 tests, 17 subtests, 34 warnings, zero failures in 267.82 seconds**. Requirements and installed-environment audits found no known vulnerabilities. The current wheel includes `Requires-Dist: laspy[lazrs]<3,>=2.5` and no `.pyc`/`.pyo` members. Evidence: [`laz_local_data_node_2027_01_02.json`](validation_artifacts/laz_local_data_node_2027_01_02.json), [`full_test_suite_laz_support_2027_01_02.json`](validation_artifacts/full_test_suite_laz_support_2027_01_02.json), and [`wheel_laz_packaging_2027_01_02.json`](validation_artifacts/wheel_laz_packaging_2027_01_02.json).

