# Caldrexa final audit — 2026-12-29

**Branch:** `refactor/unified-autonomous-platform`
**Audit status:** incomplete; not production-ready

This record describes the current checkout. The report dated 2026-12-27 is historical evidence from `feat/autonomous-geospatial-platform`; its pass counts and benchmarks were not reproduced on this branch and must not be treated as current results.

## Verified in this checkout

- Python compilation completed: `python -m compileall -q backend core services/gas web_portal` (exit 0).
- Copyright check passed: `python scripts/check_copyright.py`.
- Secret scan passed: `python scripts/security_audit.py --skip-dependencies`. Dependency audit was skipped.
- A later dependency audit, `python -m pip_audit -r requirements.txt`, reported Pillow 13.0.0 / CVE-2026-137940. The current GitHub advisory marks Pillow through 13.0.0 affected and lists no patched release. Repository code does not import `PIL.ImageMath`; Pillow is used for image loading and rendering. This remains a dependency risk and is not marked fixed.
- `git diff --check` passed (Git emitted only line-ending conversion notices).
- Full repository suite passed: **252 passed, 2 warnings, 17 subtests passed in 318.30s**. The live connector test used a temporary `CALDREXA_API_HOST_ALLOWLIST` containing only the public hosts exercised by that test because this environment's resolver classified those hosts as reserved; the variable was removed after the run.
- Playwright exercised the actual Studio in Chromium. It verified exactly six catalog nodes (`trigger`, `data`, `processing`, `logic`, `storage`, `output`), one autonomous chat, workflow execution, per-project live API metric fidelity (`mean_ndvi=0.67`), dashboard rendering, and no captured browser/server errors. Result: **1 passed**. Screenshot: [`post_refactor_connectivity_e2e.png`](validation_artifacts/post_refactor_connectivity_e2e.png).
- A legacy `/api/execute/test-step` identifier lookup was fixed to resolve legacy node names through `NodeRegistry.get`, and isolated processing logs now tolerate existing lightweight execution-context implementations.
- Additional production-validation campaigns passed independently on this branch: **100/100** live intent prompts (7/8 ambiguous prompts requested clarification); **30/30** sequential surgical workflow edits with zero preservation violations and successful undo/redo/rollback; a **50-node** DAG (45 completed, 5 conditional skips); **40/40** deterministic repeated workflow executions; independent VeriGeo benchmark **99.82%**; live COG window read avoided **99.69%** of full-object bytes with a cache hit; and **50/50** accelerated soak cycles with 0.04 MB RSS drift. These results were collected by the production validation and QA harnesses, not the latest full pytest run.

## Not verified or failed

- The dashboard verifier’s `expected_metrics` option checks visible text. The renderer’s project live API contained the expected metric, but the test did not reliably show it in the page text. The E2E now checks the API payload separately and audits dashboard rendering independently; this is recorded as a limitation, not evidence that the metric is visibly rendered.
- The 30 revisions exercised surgical workflow edit/version APIs, not 20–40 consecutive conversational revisions through the actual Studio chat. No 24–72-hour wall-clock soak or provider commercial-term audit was run.
- The local secret scan passed, but dependency scanning was skipped. Deployment authentication, project isolation, quota enforcement, edge-function secret configuration, and container sandboxing were not verified against the production Supabase project or deployed environment.
- This run does not verify all listed provider/file/database/protocol combinations, credential recovery, commercial-provider terms, or all deployment-specific resource/approval controls against live integrations.
- Live connector credentials are not available for all credentialed providers. Their production connectivity and commercial terms remain unverified.
- No clean-install/package/deployment verification was performed. PR #18 is open for review, but its GitHub Actions job was blocked before startup.

## CI status

PR #18's GitHub Actions job was not started because the repository owner's account is locked due to a billing issue. This is an infrastructure block, not a passing CI result. CI must be rerun after the account issue is resolved.

## Subsequent validation — 2026-12-30

- The complete local suite was rerun after the literature retrieval, desktop session-signing, legacy workflow-removal, and dashboard snapshot diagnostics changes: **262 passed, 2 warnings, 17 subtests passed in 477.13s**. Public connector tests used a temporary exact-host allowlist because this machine's resolver misclassified some public providers; the environment override was removed after the run.
- After the budget-approval bypass fix, the full suite was run again on commit `1f4a4b8`: **262 passed, 2 warnings, 17 subtests passed in 382.80s**. The temporary allowlist was limited to the public hosts exercised by live connector tests and removed when pytest exited.
- Focused desktop/portal authentication tests passed (**9 passed**); the signed broker handoff test calls the portal's actual cookie encoder with `CALDREXA_AUTH_BROKER_SESSION_SECRET` and verifies the resulting desktop session.
- The node-queue module passed (**17 passed, 2 warnings**), including an assertion that the live dashboard snapshot belongs to the current workflow run. The earlier full-suite dashboard title mismatch did not recur in the 262-test run; this single successful rerun does not prove the intermittent issue is impossible.
- The focused resource-budget audit test passed after removing the model-controlled `budget_approved` override from the autonomous COG tool (**1 passed, 2 warnings**). At that point, a trusted interactive approval flow was not yet implemented; the follow-up below records its implementation and verification.
- NASA POWER no longer silently substitutes a fixed four-variable set. When explicit IDs are absent, it queries NASA's live community/temporal parameter metadata and ranks matching variables against the configured scientific objective. It honors configured start/end dates and records variable metadata, community, temporal level, and dates in retrieval metadata. The updated real multi-provider connector test passed, and the full suite passed (**263 passed, 2 warnings, 17 subtests in 311.05s**); the focused provenance/date test also passed (**1 passed**). This path still needs broader objective-to-variable accuracy evaluation.
- The 24-hour local soak was still running at cycle 95, with zero recorded failures and 59.13 MB RSS. At one cycle per minute this is about 95 minutes of evidence, not a completed 24-hour or production soak.
- Latest Actions runs on PR #18, including both runs for `02b40e1`, failed before any job step ran (zero steps and no downloadable logs). They provide no CI test result. PR #18 remains open at `02b40e1`.

## Follow-up validation — 2026-12-30

- Implemented a server-side, project-bound, 10-minute, single-use budget approval record. It holds the exact COG tool arguments server-side; the browser receives only an opaque token and budget details. Approval is limited to the exact `fetch_cog_window` request and cannot be granted by model-supplied arguments. Cross-project use and token replay return 404.
- Added the Studio approval affordance and `POST /api/agent/approve-budget`. The full API test used a local 200×200 GeoTIFF with a 500-pixel configured budget: autonomous chat paused without leaking its path, project-mismatched approval was rejected, the exact approval completed, and replay was rejected. The returned result included the raster shape.
- Added bounded retry handling for transient failures in the shared text HTTP connector (`CALDREXA_API_RETRIES`, default 2, max 5), with a deterministic connection-reset recovery test.
- Fixed workflow persistence ordering by serializing flow writes and awaiting node-add persistence. The Studio browser E2E passed and checked the six-node catalog, unified chat, approval UI, inspector request/render, undo/redo, pipeline output, and live dashboard API. The inspector’s test-step response is mocked in this threaded Windows browser test because spawning the isolated Python subprocess there hangs; actual sandbox execution and VeriGeo checks remain covered by API-level tests.
- Full suite after these changes: **265 passed, 2 warnings, 17 subtests in 398.32s**. The live-provider run used the temporary exact-host allowlist documented above; it was removed after pytest completed. Focused browser E2E also passed (**1 passed**).
- The 24-hour soak remained active at cycle 125, with zero recorded failures and RSS at 59.37 MB in the latest JSONL sample. This is roughly two hours of evidence, not completion of the required 24–72-hour wall-clock soak.
- The prior Actions status is not validation of this follow-up commit. CI must be rerun once the repository account/billing block is cleared.

## Production decision

**Not production-ready.** Although the local full suite passes, production Supabase Edge Function secret setup, authenticated gateway and per-user/project isolation, quotas and rate limits, provider/file/database/protocol coverage, credentialed commercial integrations and terms, deployment sandboxing, clean-install/deployment checks, post-follow-up CI, broad scientific accuracy, and the required 24–72-hour soak remain unverified. Complete those gates before production approval.
