# Caldrexa pre-deployment E2E report

Run date: 2026-12-20 (Windows, Python 3.11)

Current full regression after the QGIS-style catalog/planner and dashboard lifecycle fixes: **134 passed, 0 failed, 7 subtests passed**. The API runtime smoke test returned `HEALTH_OK` on port 8877.

## Verified PASS

| Check | Result | Evidence |
|---|---:|---|
| Full pytest suite | PASS | 134 passed, 0 failed, 7 subtests, 336.73 s |
| CICE/recovery + production hardening | PASS | 20 passed, 14.03 s |
| Backend `/api/health`, `/health`, catalog | PASS | HTTP 200 against uvicorn on 8877 |
| Existing generated dashboard rendering | PASS | `/006/dashboard`, `/009/dashboard`, `/012/dashboard` all HTTP 200 |
| Workflow compile (a–j) | PASS | 10/10 produced valid unique node graphs; node counts 2–4 |
| Local invalid path | PASS | `failed: Local file not found: ...\\missing` |
| Local GeoJSON + CSV ingestion | PASS | Real temp files read through queue/test-step path |
| Local GeoTIFF ingestion | PASS | Real 64×64 EPSG:4326 raster; mean=1.0, raster metadata/preview generated |
| Large vector generation | PASS | 50,000 points, 5.63 MB GeoJSON created and parsed |
| Queue sequential stress | PASS | 15/15 completed; 2,050–7,513 ms |
| Queue concurrent stress | PASS | 5/5 completed; 6,478–16,034 ms; no lock errors |
| Queue dashboard render | PASS | `/stress_e2e/dashboard` HTTP 200, 19,307 bytes |
| Empty project dashboard lifecycle | PASS | API-created and saved empty flow serves a generated dashboard shell with HTTP 200 before first run |
| Process memory sampling during stress | PASS | RSS 64.21–133.61 MB across 15 sequential + 5 concurrent runs; no monotonic growth observed |
| OS-level worker interruption/restart | PASS | `run_815457a7a51e` was running before kill and became `failed` after restart/stale recovery |
| Packaged EXE build/smoke | PASS | PyInstaller success; `dist/CaldrexaStudio.exe`; runtime `/api/health` 200 on dynamic port 8766 |

## Real provider queue execution

The live HTTP queue was used (no mocks). Terminal results:

| Workflow | Result | Run duration |
|---|---:|---:|
| Esri + SAM3 ship detection | PASS | 77,204.5 ms |
| High-resolution aircraft detection | PASS | 96,393.9 ms |
| Sentinel-2 NDVI | PASS | 36,028.0 ms |
| Ahmedabad weather + alert | PASS | 11,215.7 ms |
| USGS Nepal earthquake | PASS after fallback fix | 38,731.9 ms |
| Open-Meteo AQI Delhi/Mumbai | PASS | 2,936.2 ms |
| NASA EONET | PASS | 11,699.2 ms |
| OpenStreetMap GIFT City | PASS | 68,252.6 ms |
| Oversized bbox bounded execution | PASS | 8,286.6 ms |

USGS was first observed failing only at the optional AI summary because the configured providers returned Anthropic 401, OpenRouter 429, and the local FreeLLM endpoint was unavailable. `AiPromptNode` now preserves verified upstream data and emits a clearly labelled deterministic text fallback on provider outage. The real queue rerun completed all four nodes successfully (`run_9e3c02c245d9`). Strict JSON/Python AI modes still fail rather than silently changing their contract.

## Not fully verified / environment-limited

1. The ten compiled prompts were executed where their nodes were selected by the compiler. The provider rerun plus the fallback fix brought the USGS workflow to PASS.
2. The 50,000-point test verifies creation/parsing, not a full 50,000-feature remote raster aggregation. A production-scale raster download/tiling run requires provider credentials and a bounded test AOI.
3. Stress timings and RSS sampling were collected; no SQLite `database is locked` errors or stuck runs were observed. CPU sampling was inconclusive because the short jobs completed between psutil intervals.
4. OS-level kill/restart recovery is now verified. A startup bug that hard-coded 900 seconds was fixed to use the configured bounded stale timeout; the controlled rerun marked the interrupted run failed cleanly.

The only initial automated failure was a project-ID regression (`project`/prompt slug instead of numeric workspace IDs); it was fixed in `core/dynamic_compiler.py` and `core/dashboard_synthesizer.py`, then the full suite passed.
