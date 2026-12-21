# Caldrexa Studio AI end-to-end QA — blocked

Date: 2026-12-20

## Status and evidence

The requested end-to-end campaign could not be started. Antigravity processes were present on the host, and a process was listening on 127.0.0.1:8765, the local Studio port documented in the repository README. Neither observation establishes that the Studio UI is usable or that its AI provider works. This session did not expose an Antigravity browser-control tool, so no browser interaction was possible. The plugin directory search did not identify an Antigravity browser connector. No backend calls were used to create, modify, or execute workflows.

## Campaign results

| Measure | Result |
| --- | --- |
| Free-LLM-generated workflow prompts | 0 of 50; blocked |
| Workflows created and executed through Studio | 0; blocked |
| Natural-language project modifications | 0; blocked |
| Complex-use-case consistency trials | 0 of 40; blocked |
| Passes / failures | 0 / 0; no tests executed |
| Pass or failure rate | Not measurable (zero tests executed) |
| Response time, memory, processing accuracy, AI consistency | Not measured |
| Screenshots, execution logs, or output data | None captured |
| Product defects identified or fixed | None established |

The requested coverage of raster, vector, satellite imagery, GeoTIFF, GeoJSON, DEM, spatial analysis, APIs, databases, Python processing, automation, dashboards, large data, invalid inputs, repeated execution, failures, recovery, and project integrity remains untested. Production readiness cannot be assessed from this run.

## Unblock and resume

Provide this session with interactive control of the running Antigravity browser and access to the local Studio. Confirm an available free LLM provider through the appropriate interface. Then execute the requested campaign through the Studio UI, recording each prompt, workflow and modification, elapsed time, outcome, error, evidence and screenshot. Inspect generated code, configurations, connections, execution and results; investigate actual failures, fix their root causes separately, and rerun failed scenarios in the browser. Record unavailable datasets, credentials, limits and other obstacles as blocked, and calculate rates only from completed tests with explicit denominators.
