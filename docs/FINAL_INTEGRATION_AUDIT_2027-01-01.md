# Caldrexa Final Integration Audit — 2027-01-01

Copyright © 2026 Caldrexa. All rights reserved. Proprietary and confidential software.

Last updated: **2027-01-02 03:06 UTC**.

> **Current verdict: NOT production-ready.** This is the current evidence snapshot, not a release certification. The local implementation and validation are substantial, but the full 24-hour soak, hosted CI, live core API deployment, and several scope-wide measurements remain incomplete or unverified. Do not push this state to `main` as a production release.

## Architecture, APIs, and nodes

- The current architecture, subsystem map, and historical verification are documented in [`ARCHITECTURE.md`](ARCHITECTURE.md), [`AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md`](AUTONOMOUS_PLATFORM_AUDIT_AND_READINESS_REPORT.md), and [`RELEASE_READINESS.md`](RELEASE_READINESS.md). Current local source includes the autonomous engine, project/version memory, queue/worker, universal data registry, VeriGeo, dashboard synthesis, and sandbox.
- Studio defines the six user-facing universal classes: Trigger, Data, Processing, Logic, Storage, and Output. A local 50-node/72-edge DAG completed successfully: 45 nodes executed, 5 conditional branches skipped, 9.968 seconds. Evidence: [`production_validation_summary.json`](validation_artifacts/production_validation_summary.json).
- The full repository suite passed **377 tests, 17 subtests, 34 warnings, 0 failures** in 242.90 seconds. Evidence: [`full_test_suite_final_2027_01_01.json`](validation_artifacts/full_test_suite_final_2027_01_01.json).
- Local API and browser validation passed the recorded routes and scenarios. This does **not** prove every backend endpoint or every provider path has exhaustive end-to-end coverage. The deployed public API requirement is currently unmet (see Deployment and CI).

## Browser, conversational editing, and execution

- The Studio Chromium campaign recorded **100/100 completed prompts** with valid results and persisted project flows: [`studio_browser_100_prompts_current.json`](validation_artifacts/studio_browser_100_prompts_current.json).
- Thirty sequential conversational edits recorded 31 revisions, zero preservation violations, and successful undo, redo, and rollback. The production harness also executed the same two-node Trigger→Python pipeline **50 times**, with zero failures and 0.06 MB RSS delta. These are local execution results; they are not measurements of deployed multi-tenant behavior.
- Playwright dashboard validation returned HTTP 200 with no console/page/network errors and matched 2/2 checked values. Screenshots: [`browser_e2e_product_dashboard_20270101.png`](validation_artifacts/browser_e2e_product_dashboard_20270101.png) and [`studio_ui_live_e2e.png`](validation_artifacts/studio_ui_live_e2e.png). These screenshots cover the checked dashboard views, not every inspector/control/connection interaction requested in the objective.

## Scientific validation and research

- VeriGeo’s deterministic known-truth benchmark reports **99.82% overall** across the listed synthetic/known-truth domains. This is a software benchmark result, not a claim of real-world scientific accuracy. The per-domain figures and metrics are in [`production_validation_summary.json`](validation_artifacts/production_validation_summary.json).
- A live Planetary Computer COG test read a 180×180 AOI window, avoided **99.69%** of the full-scene bytes, and hit cache on repeat. Evidence: [`live_cog_aoi_streaming_2027_01_01.json`](validation_artifacts/live_cog_aoi_streaming_2027_01_01.json) and the container run [`docker_stac_cog_runtime_2027_01_01.json`](validation_artifacts/docker_stac_cog_runtime_2027_01_01.json).
- Live connector and literature-provider evidence is recorded in [`open_connectors_live_validation_2027_01_01.json`](validation_artifacts/open_connectors_live_validation_2027_01_01.json), [`scientific_literature_live_strict_audit_2027_01_01.json`](validation_artifacts/scientific_literature_live_strict_audit_2027_01_01.json), and [`scientific_literature_live_fallback_audit_2027_01_01.json`](validation_artifacts/scientific_literature_live_fallback_audit_2027_01_01.json). Credential-blocked providers and licensing limits remain separate from successful public-provider tests.
- The deterministic VeriGeo `runtime_repair` case reports 100% in its benchmark. A representative **end-to-end autonomous repair success rate** across intentional failures, alternative methods, rollback, and real provider errors has not been measured; no broader repair-rate claim is made.

## Performance, resilience, and cost

- Recorded local performance includes the 50-node DAG above, windowed COG and cache timings, and a 50-run small-workflow stress loop. The Jan 1 soak stopped after cycle 519 at 2027-01-01T18:10:45Z, after less than 9 hours; it does **not** satisfy the 24-hour gate. The old execution session was no longer addressable and no soak process remained; the available evidence does not establish the operating-system-level cause. The Jan 2 run is recorded in [`soak_24h_goal_verified_2027_01_02.jsonl`](validation_artifacts/soak_24h_goal_verified_2027_01_02.jsonl). A Task Scheduler owned supervisor (PID 2908 at the 03:20 UTC checkpoint) adopted it without restarting the soak, persists state/events under the ignored local `soak_supervisor` directory, starts at current-user logon, and has three one-minute task-level retries configured with a 30-hour task limit. Duplicate invocation was verified to exit without changing the active soak process IDs or restart count. At the checkpoint, cycle 17 passed, cumulative failures were zero, and restarts were zero. The 24-hour gate remains open until the complete run log is audited.
- No paid subscription was activated during these checks. **Actual provider, infrastructure, and LLM dollar costs were not measured**, so production cost is unknown and is not claimed to be $0. The direct live LLM smoke result is [`live_llm_smoke_2027_01_01.json`](validation_artifacts/live_llm_smoke_2027_01_01.json).

## Security and packaging

- The recorded secret scan passed and `pip-audit` found no known vulnerabilities apart from one ignored advisory, `CVE-2026-137940`. The mitigation blocks generated-code access to `PIL.ImageMath`; Pillow’s upstream advisory lists 13.1.0 as patched, and the audited environment still awaits that release. Evidence: [`security_audit_current_2027_01_01.json`](validation_artifacts/security_audit_current_2027_01_01.json) and [`security_audit_2027_01_01.json`](validation_artifacts/security_audit_2027_01_01.json).
- A clean `git archive` of source commit `c6ea1d4` built a wheel without warnings, installed into an isolated target, and ran outside the source tree. Packaged API health and `/api/gas/agents` both returned 200; the wheel exposed 15 local agents and imported the GAS client; `pip check` was clean; `LicenseRef-Proprietary`, `LICENSE`, and `THIRD_PARTY_NOTICES.md` were present. Evidence: [`wheel_packaging_current_head_2027_01_02.json`](validation_artifacts/wheel_packaging_current_head_2027_01_02.json). Local Docker API/worker/package-worker smoke evidence is in [`docker_runtime_smoke_2027_01_01.json`](validation_artifacts/docker_runtime_smoke_2027_01_01.json). These checks do not replace hosted CI or a deployed core API check.

## Removed files and branch scope

- At the report baseline, the branch was **239 commits ahead of `origin/main`**. Its three-dot diff then recorded 139 deleted, 192 added, 151 modified, and 1 renamed path. The deleted path inventory is [`removed_files_from_origin_main_2027_01_01.txt`](validation_artifacts/removed_files_from_origin_main_2027_01_01.txt).
- Commit `6502baa` describes a broad repository cleanup. The inventory includes branding assets, a separate GAS canvas/docs/examples/tests, and other paths. A bounded textual scan found no direct references to the 38 deleted asset paths and four code-basename matches, all classified as tests asserting removals or the optional `openrouter_client` constructor argument. The exact scan scope and matches are recorded in [`removed_file_reference_audit_2027_01_01.json`](validation_artifacts/removed_file_reference_audit_2027_01_01.json). This is not proof that every deletion is unused; the deletion rationale still needs requirement-level review before merge.

## Deployment, hosted CI, and remaining gates

- Public health probes identify the Vercel endpoint as `caldrexa-web-auth`; `/api/projects` serves portal HTML, and the Render OS candidate returns 404. No live core execution API deployment is configured. Evidence: [`deployment_health_final_recheck_2027_01_01.json`](validation_artifacts/deployment_health_final_recheck_2027_01_01.json).
- GitHub Actions did not start either recorded job because the account is billing-locked (`runner_id=0`, no steps). The repository has 0 Actions secrets and 0 variables. PR #18 still points to stale head `f9f920852507ff46560d976d7df2f1333016662b`. Evidence: [`github_actions_billing_lock_2027_01_01.json`](validation_artifacts/github_actions_billing_lock_2027_01_01.json).
- Local environment inspection found no Render, Vercel, or Supabase deployment credentials. The public portal/auth service does not satisfy the deployed core API, authenticated execution, worker, or end-to-end Supabase gateway gates.
- The full requirement set also includes provider-by-provider credential/license checks, project isolation and per-user quota enforcement on deployed routes, all UI inspectors/controls, broader scientific ground truth, actual autonomous-repair rates, and measured provider/infrastructure costs. Evidence listed above is partial for these requirements; each remains open where full-scope evidence is absent.

**Release decision:** keep the goal open and do not push to `main` as production-ready. After the soak completes, rerun the final audits against the complete log. Hosted CI, a live core deployment, credentials/configuration, cost attribution, and the remaining full-scope evidence still require external state or further verification.
