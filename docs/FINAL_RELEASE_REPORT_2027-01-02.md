# Caldrexa AI Windows desktop release candidate 1.0.0

**Status: candidate built and locally smoke-tested; not production-certified.**
The current branch is in [PR #19](https://github.com/sutharprin098/Caldrexa/pull/19),
which is open and mergeable. It has not been merged to `main`.

## Build and install

- Self-contained installer: `dist/CaldrexaSetup.exe` — 211,189,248 bytes.
- Portable application package: `dist/CaldrexaStudio-win64.zip` — 211,159,513 bytes.
- The installer embeds the full ZIP payload; its embedded SHA-256 matches the portable package. The package contains the Python/GIS runtime, backend, core, UI, assets, dashboard skill, and PROJ database.
- Setup installs per-user, creates Desktop and Start Menu shortcuts, and registers an uninstaller. Application data remains under `%LOCALAPPDATA%\Caldrexa\data` across restarts and upgrades.
- Install instructions are in [`README.md`](../README.md).

## Validation

- An isolated temporary install on this Windows development host completed with exit code 0. The installed app returned HTTP 200 for health and Studio, created a project, returned its flow, and retained the project after restart. Uninstall removed the test installation, shortcuts, and registration; the host's prior shortcuts and uninstall registration were restored.
- Final focused regression: **28 passed, 2 warnings, zero failures** in 67.71 seconds. The earlier complete suite passed **412 tests, 17 subtests, 34 warnings, zero failures** before the final launcher/installer changes.
- Startup now uses a single-instance guard, chooses an available local port, and opens Studio only after the backend health check succeeds. The packaged application uses the Windows GUI bootloader with no console window.
- Build hashes and command results are recorded in [`windows_desktop_final_release_2027_01_02.json`](validation_artifacts/windows_desktop_final_release_2027_01_02.json).
- After syncing the PR branch with current `main`, the portal endpoint/page regression passed **1 test, 2 warnings, zero failures** in 6.26 seconds.

## Gates still open

- This was not a clean Windows VM test. Live Google/Supabase login and one-click online publishing could not be verified from a clean installation.
- GitHub Actions is blocked by repository billing. Production deployment credentials for Render, Vercel, and Supabase are unavailable here.
- The latest GitHub `test-and-security` run failed before executing steps; a second run was queued, and the Vercel preview was pending at the last status read. Hosted checks were not retried.
- Commercial satellite providers were not tested with authorized customer credentials; BlackSky remains fail-closed without a verified API contract.
- The 24-hour soak has not completed its final log audit. It was left running without polling or restart.
- Representative live-LLM repair rates and provider/infrastructure costs remain unmeasured.

Do not merge this candidate to `main` until these mandatory gates have evidence.
